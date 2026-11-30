import copy
import json
import shutil
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import add_recipe, write_store

import catalogue
import install
import runner as runner_mod
import storeindex as storeindex_mod
from focus import SHELL_APPID, Window

GB = 1024**3

RECIPES = {
    "es-de": """
id: es-de
title: EmulationStation
image: couchdogs-es-de:local
mem_limit: 6g
copies: one
store:
  about: Retro games from your ROM folder
  kind: play
  size: 6g
  build: es-de
  redistribute: false
""",
    "plex": """
id: plex
title: Plex
image: couchdogs-plex:local
mem_limit: 4g
copies: one
home_gesture: long
store:
  about: Your Plex server's films, shows and music
  kind: watch
  size: 2g
  build: plex
  redistribute: false
""",
    "tube": """
id: tube
title: Tube
image: couchdogs-tube:local
mem_limit: 1g
pads: one
""",
    "big": """
id: big
title: Big
image: ghcr.io/x/big@sha256:%s
mem_limit: 10g
""" % ("b" * 64),
    "broken": """
id: broken
title: Broken
image: ghcr.io/x/app:latest
mem_limit: 1g
""",
}


class FakeDocker:
    """Containers by name, shaped like the Engine API's list and inspect."""

    def __init__(self):
        self.containers = {}  # name -> {"labels", "state", "mounts", "memory"}
        self.images = {"couchdogs-es-de:local", "couchdogs-plex:local"}
        self.image_labels = {}  # image -> the labels its build left
        self.image_sizes = {}  # image -> Docker's Size in bytes (none: no Size field)
        self.image_ids = {}  # image -> its Id, when a test rebuilt it (default: the name)
        self.calls = []

    def add(self, name, labels, state="running", mounts=(), memory=0, exit_code=0, image=None):
        self.containers[name] = {"labels": dict(labels), "state": state,
                                 "mounts": list(mounts), "memory": memory,
                                 "exit_code": exit_code, "image": image}

    def _entry(self, name, c):
        return {"Names": ["/" + name], "Labels": dict(c["labels"]), "State": c["state"],
                "Mounts": [{"Type": "bind", "Source": s, "Destination": d} for s, d in c["mounts"]]}

    def list(self, labels):
        self.calls.append(("list", labels))
        return [self._entry(n, c) for n, c in self.containers.items()
                if all(c["labels"].get(k) == v for k, v in labels.items())]

    def inspect(self, name):
        c = self.containers.get(name)
        if c is None:
            return None
        return {"Name": "/" + name, "Config": {"Labels": dict(c["labels"])},
                "State": {"Status": c["state"], "Running": c["state"] in ("running", "paused"),
                          "Paused": c["state"] == "paused",
                          "ExitCode": c.get("exit_code", 0)},
                "Image": c.get("image"),
                "HostConfig": {"Memory": c["memory"]}}

    def image_inspect(self, image):
        if image not in self.images:
            return None
        found = {"Id": self.image_ids.get(image, image),
                 "Config": {"Labels": dict(self.image_labels.get(image, {}))}}
        if image in self.image_sizes:
            found["Size"] = self.image_sizes[image]
        return found

    def remove_image(self, image):
        self.calls.append(("remove_image", image))
        self.images.discard(image)

    def pull(self, image):
        self.calls.append(("pull", image))
        self.images.add(image)

    def create(self, name, body):
        self.calls.append(("create", name, body))
        self.add(name, body["Labels"], state="created",
                 memory=body["HostConfig"]["Memory"],
                 image=self.image_ids.get(body.get("Image"), body.get("Image")))
        return "id-" + name

    def start(self, name):
        self.calls.append(("start", name))
        self.containers[name]["state"] = "running"

    def stop(self, name, timeout=15):
        self.calls.append(("stop", name, timeout))
        self.containers[name]["state"] = "exited"

    def pause(self, name):
        # The daemon refuses both unless the container is in the other state.
        self.calls.append(("pause", name))
        if self.containers[name]["state"] != "running":
            raise runner_mod.DockerError(500, f"Container {name} is not running")
        self.containers[name]["state"] = "paused"

    def unpause(self, name):
        self.calls.append(("unpause", name))
        if self.containers[name]["state"] != "paused":
            raise runner_mod.DockerError(500, f"Container {name} is not paused")
        self.containers[name]["state"] = "running"

    def remove(self, name, **kw):
        self.calls.append(("remove", name, kw))
        if self.containers[name]["state"] == "paused":
            raise runner_mod.DockerError(409, "You cannot remove a paused container")
        del self.containers[name]

    def restart(self, name, timeout=15):
        self.calls.append(("restart", name))

    def exec(self, name, cmd, user="root", timeout=30):
        # A device screen's X11 goes through docker exec (screens.py).
        self.calls.append(("exec", name, list(cmd)))
        return 0, ""

    def named(self, op):
        return [c for c in self.calls if c[0] == op]


class FakeScreen:
    """Never raises, like focus.Screen: reads give []/None, writes give bool."""

    def __init__(self):
        self.up = True
        self.wins = []  # Window
        self.base = None
        self.tags = {}
        self.base_sets = []
        self.focus = None  # GAMESCOPE_FOCUSED_APP: set by a test, as Gamescope would
        self.focus_reads = 0
        self.xprop_fails = False  # xprop timed out: no answer, not "unset"

    def ready(self):
        return self.up

    def windows(self):
        return [Window(w.id, w.machine, self.tags.get(w.id, w.appid)) for w in self.wins] if self.up else []

    def tag(self, window_id, appid):
        if not self.up:
            return False
        self.tags[window_id] = appid
        return True

    def baselayer(self):
        return self.base if self.up and not self.xprop_fails else None

    def baselayer_unset(self):
        return self.up and not self.xprop_fails and self.base is None

    def set_baselayer(self, appid):
        if not self.up:
            return False
        self.base = appid
        self.base_sets.append(appid)
        return True

    def focused(self):
        self.focus_reads += 1
        return self.focus if self.up else None

    def describe(self):
        return "described"


class FakePadd:
    def __init__(self):
        self.calls = []

    def front(self, screen, container, gesture, pads="all"):
        self.calls.append(("front", screen, container, gesture) + ((pads,) if pads != "all" else ()))

    def forget(self, container):
        self.calls.append(("forget", container))

    def joins(self, joins):
        self.calls.append(("joins", dict(joins)))

    def prompt(self, screen, prompt_id):
        self.calls.append(("prompt", screen, prompt_id))


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def env(tmp_path: Path):
    # The build folders the recipes name, so catalogue.check_build passes.
    images = tmp_path / "images"
    for build in ("base", "es-de", "plex"):
        (images / build).mkdir(parents=True)
        (images / build / "Dockerfile").write_text("FROM scratch\n")
    env = {
        "DATA_DIR": "/data",
        "COUCHDOGS_MEM_BUDGET": "8g",
        "IMAGES_DIR": str(images),
        "STATE_DIR": str(tmp_path / "state"),
    }
    # Recipes come from the store's verified cache now (ADR 0030).
    write_store(env, RECIPES)
    return env


class FakeBuild:
    """A buildx that builds nothing: records the argv and exits 0."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, on_line):
        self.calls.append(list(argv))
        return 0


def fake_installer(env, docker):
    """The real Installer with a build that never runs (its worker is not
    started): a request stays queued, which is a pressed Install."""
    free = SimpleNamespace(f_bavail=100 * 1024**2, f_frsize=1024)  # 100 GB
    return install.Installer(env, docker, run=FakeBuild(),
                             statvfs=lambda path: free, start=lambda fn: None)


def mark_installed(r, build: str, image: str):
    """The image a good build of `build` leaves here: its source label."""
    r.docker.image_labels[image] = {
        install.SOURCE_LABEL: catalogue.source_hash(Path(r.env["IMAGES_DIR"]), build)}


@pytest.fixture(autouse=True)
def apps_dir(monkeypatch):
    """The runner's /couchdogs/apps in a tmp dir; chown recorded (tests are not root)."""
    chowned = []
    monkeypatch.setattr(runner_mod.os, "chown",
                        lambda path, uid, gid: chowned.append((Path(path), uid, gid)))
    return chowned


@pytest.fixture
def r(env, apps_dir):
    docker, screen, padd, clock = FakeDocker(), FakeScreen(), FakePadd(), Clock()
    run = runner_mod.Runner(env, docker, screen, padd, clock=clock)
    run.docker, run.screen, run.padd, run.clock = docker, screen, padd, clock
    run.installer = fake_installer(env, docker)
    run.chowned = apps_dir
    return run


def app_labels(app, appid, started=1, screen="tv"):
    return {"couchdogs.screen": screen, "couchdogs.app": app,
            "couchdogs.appid": str(appid), "couchdogs.started": str(started)}


def test_launch_starts_and_fronts(r):
    assert r.launch("es-de") == {"started": "es-de"}
    (create,) = r.docker.named("create")
    assert create[1] == "couchdogs-tv-es-de"
    assert create[2]["HostConfig"]["Memory"] == create[2]["HostConfig"]["MemorySwap"] == 6 * GB
    assert r.docker.named("start") == [("start", "couchdogs-tv-es-de")]
    assert r.screen.base == 1000
    assert r.padd.calls[-1] == ("front", "tv", "couchdogs-tv-es-de", "short")
    assert r.front() == "es-de"
    assert r.docker.named("pull") == []  # our own image is there


def test_launch_passes_the_recipes_pads_mode(r):
    # A Chromium app gets one shared pad (ADR 0026); the shell gets them all.
    r.docker.images.add("couchdogs-tube:local")
    r.launch("tube")
    assert r.padd.calls[-1] == ("front", "tv", "couchdogs-tv-tube", "short", "one")
    r.go_home()
    assert r.padd.calls[-1] == ("front", "tv", "couchdogs-tv-shell", "short")


def test_launch_running_only_fronts(r):
    r.launch("es-de")
    r.go_home()
    assert r.screen.base == SHELL_APPID
    r.launch("es-de")
    assert len(r.docker.named("create")) == 1
    assert r.screen.base == 1000
    assert r.front() == "es-de"


def test_go_home_sets_shell_baselayer(r):
    r.launch("plex")
    state = r.go_home()
    assert r.screen.base == SHELL_APPID
    assert r.padd.calls[-1] == ("front", "tv", "couchdogs-tv-shell", "short")
    assert r.front() is None
    assert {a["id"]: a["running"] for a in state["apps"]}["plex"] is True


def input_daemon(tmp_path):
    """A real input daemon socket: what the runner sends is what a test reads."""
    path = tmp_path / "input.sock"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(str(path))
    sock.settimeout(2)
    return path, sock


def touch_runner(r, path):
    run = runner_mod.Runner(r.env, r.docker, r.screen, r.padd, clock=r.clock,
                            input_socket=path)
    run.installer = r.installer
    return run


def touch_message(sock):
    return json.loads(sock.recv(4096))


def test_the_shell_in_front_is_scroll(r, tmp_path):
    path, sock = input_daemon(tmp_path)
    touch_runner(r, path)
    assert touch_message(sock) == {"op": "touch-mode", "mode": "scroll"}


def test_a_watch_app_in_front_is_scroll(r, tmp_path):
    path, sock = input_daemon(tmp_path)
    run = touch_runner(r, path)
    touch_message(sock)  # the start tells the shell
    run.launch("plex")
    assert touch_message(sock) == {"op": "touch-mode", "mode": "scroll"}


def test_a_play_app_in_front_is_drag(r, tmp_path):
    path, sock = input_daemon(tmp_path)
    run = touch_runner(r, path)
    touch_message(sock)  # the start tells the shell
    run.launch("es-de")
    assert touch_message(sock) == {"op": "touch-mode", "mode": "drag"}


def test_the_mode_follows_home(r, tmp_path):
    path, sock = input_daemon(tmp_path)
    run = touch_runner(r, path)
    touch_message(sock)  # the start tells the shell
    run.launch("es-de")
    assert touch_message(sock)["mode"] == "drag"
    run.go_home()
    assert touch_message(sock)["mode"] == "scroll"


def test_no_input_socket_sends_nothing_and_does_not_fail(r):
    assert r.input_socket is None
    r.launch("es-de")
    r.go_home()  # no socket, no error


def test_a_missing_daemon_is_not_an_error(env, tmp_path, capsys):
    # Nobody bound there: the runner says it once and never raises or repeats.
    path = tmp_path / "nobody.sock"
    run = runner_mod.Runner(env, FakeDocker(), FakeScreen(), FakePadd(),
                            clock=Clock(), input_socket=path)
    assert "input daemon" in capsys.readouterr().err
    run.reconcile()
    run.reconcile()
    assert "input daemon" not in capsys.readouterr().err


def test_state_has_no_side_effects(r):
    r.launch("es-de")
    calls, sets, padd = list(r.docker.calls), list(r.screen.base_sets), list(r.padd.calls)
    first, second = r.state(), r.state()
    assert first == second
    assert r.screen.base == 1000
    assert r.screen.base_sets == sets and r.padd.calls == padd
    assert all(c[0] == "list" for c in r.docker.calls[len(calls):])
    apps = {a["id"]: a for a in first["apps"]}
    assert apps["es-de"] == {"id": "es-de", "title": "EmulationStation",
                             "icon": "/api/store/icon/es-de", "kind": "play",
                             "running": True, "paused": False, "front": True, "shown": False,
                             "on": None}
    assert apps["plex"]["running"] is False and apps["plex"]["front"] is False
    assert "broken" not in apps
    # A broken recipe from the index is named by its app id, not a file.
    assert any(e.startswith("broken:") for e in first["errors"])


def test_state_says_which_other_screen_runs_an_app(r, env):
    # One copy per app (ADR 0027): a tile whose app runs elsewhere says where,
    # so the home can badge it "On <screen>" before A opens the busy card.
    device = "d0123456789ab"
    dev = runner_mod.Runner(env, r.docker, r.screen, r.padd, clock=r.clock, screen_id=device)
    dev.installer = r.installer
    dev.launch("plex")
    apps = {a["id"]: a for a in r.state()["apps"]}
    assert apps["plex"]["on"] == device and apps["plex"]["running"] is False
    assert apps["es-de"]["on"] is None
    # On its own screen it is running there, not "on" another one.
    mine = {a["id"]: a for a in dev.state()["apps"]}
    assert mine["plex"]["on"] is None and mine["plex"]["running"] is True


def test_state_keeps_this_screens_copy_over_a_stray_one(r, env):
    # A stray second copy on another screen (left from before ADR 0027, or a
    # race) must not hide this screen's own: running here, not "on" there.
    device = "d0123456789ab"
    r.launch("plex")
    stray = copy.deepcopy(r.docker.containers["couchdogs-tv-plex"])
    for key in ("labels", "Labels"):
        if key in stray:
            stray[key]["couchdogs.screen"] = device
    r.docker.containers[f"couchdogs-{device}-plex"] = stray
    apps = {a["id"]: a for a in r.state()["apps"]}
    assert apps["plex"]["running"] is True and apps["plex"]["on"] is None

def test_state_lists_installed_apps_only(r):
    # Installed is the image being here: a recipe whose image is not is a
    # Store install away, not a home tile that fails when pressed.
    r.docker.images.discard("couchdogs-plex:local")
    apps = {a["id"]: a for a in r.state()["apps"]}
    assert "plex" not in apps
    assert apps["es-de"]["title"] == "EmulationStation"
    assert "big" not in apps  # a registry image that was never pulled


def test_front_app_exit_returns_home(r):
    # Review Focus 1: ES-DE "Quit", a crash or an OOM kill must bring the shell back.
    r.launch("es-de")
    r.docker.containers["couchdogs-tv-es-de"]["state"] = "exited"
    r.reconcile()
    assert r.screen.base == SHELL_APPID
    assert r.front() is None
    assert "couchdogs-tv-es-de" not in r.docker.containers
    assert ("forget", "couchdogs-tv-es-de") in r.padd.calls
    assert r.padd.calls[-1] == ("front", "tv", "couchdogs-tv-shell", "short")
    (remove,) = r.docker.named("remove")
    assert remove == ("remove", "couchdogs-tv-es-de", {})


def test_a_launched_app_that_never_shows_goes_home_and_stops(r, capsys):
    # Review: Spotify started, the baselayer pointed at it, but Gamescope
    # stayed focused on the shell: a frozen TV and no input. After the
    # generous wait, stop it (not leave it behind the home) and say so.
    r._start = lambda fn: fn()
    notices = []
    r.notify = notices.append
    r.launch("es-de")
    r.screen.focus = SHELL_APPID
    r.clock.now += runner_mod.UNSHOWN_AFTER - 1
    r.reconcile()
    assert r.front() == "es-de"
    assert r.docker.containers["couchdogs-tv-es-de"]["state"] == "running"
    r.clock.now += 1
    r.reconcile()
    assert r.front() is None and r.screen.base == SHELL_APPID
    assert "couchdogs-tv-es-de" not in r.docker.containers
    assert ("stop", "couchdogs-tv-es-de", 15) in r.docker.calls
    assert ("forget", "couchdogs-tv-es-de") in r.padd.calls
    assert notices == ["EmulationStation did not open"]
    assert "without its window" in capsys.readouterr().err


def test_an_app_that_showed_once_is_not_stopped_by_the_watchdog(r):
    # A slow app that did come up must never be killed if focus leaves it
    # later: only a launch that never showed is the bug.
    r._start = lambda fn: fn()
    r.launch("es-de")
    r.screen.focus = 1000
    r.reconcile()
    r.clock.now += runner_mod.UNSHOWN_AFTER + 10
    r.screen.focus = SHELL_APPID
    r.reconcile()
    assert r.front() == "es-de"
    assert r.docker.containers["couchdogs-tv-es-de"]["state"] == "running"


def test_a_screen_that_is_down_does_not_stop_the_front_app(r):
    # No answer from the screen is not "the window never showed": the app may
    # be fine and the screen on its way back.
    r._start = lambda fn: fn()
    r.launch("es-de")
    r.screen.focus = SHELL_APPID
    r.screen.up = False
    r.clock.now += runner_mod.UNSHOWN_AFTER + 1
    r.reconcile()
    assert r.front() == "es-de"
    assert r.docker.containers["couchdogs-tv-es-de"]["state"] == "running"


def test_needs_stop_when_over_budget(r):
    r.launch("es-de")
    before = list(r.docker.calls)
    assert r.launch("plex") == {"needs_stop": ["es-de"], "stop_on": {"es-de": "this screen"}}
    assert [c for c in r.docker.calls[len(before):] if c[0] != "list"] == []
    assert r.docker.containers["couchdogs-tv-es-de"]["state"] == "running"
    assert r.screen.base == 1000


def test_needs_stop_oldest_first(r, env):
    for rid, size in (("a", "3g"), ("b", "3g")):
        add_recipe(env, rid, f"id: {rid}\ntitle: {rid}\nimage: couchdogs-{rid}:local\n"
                             f"mem_limit: {size}\n")
    r.docker.add("couchdogs-tv-b", app_labels("b", 1001, started=200))
    r.docker.add("couchdogs-tv-a", app_labels("a", 1000, started=100))
    # 6g used, Plex 4g: freeing the oldest (a, 3g) is enough.
    assert r.launch("plex") == {"needs_stop": ["a"], "stop_on": {"a": "this screen"}}
    r.docker.add("couchdogs-tv-es-de", app_labels("es-de", 1002, started=50))
    # 12g used: es-de (6g) and a (3g) leave 3g, plus 4g fits.
    assert r.launch("plex") == {"needs_stop": ["es-de", "a"], "stop_on": {"es-de": "this screen", "a": "this screen"}}


def test_confirmed_stop_then_start(r):
    r.launch("es-de")
    assert r.launch("plex", confirm_stop=True) == {"started": "plex"}
    ops = [c[:2] for c in r.docker.calls if c[0] in ("stop", "remove", "create", "start")]
    assert ops == [("create", "couchdogs-tv-es-de"), ("start", "couchdogs-tv-es-de"),
                   ("stop", "couchdogs-tv-es-de"), ("remove", "couchdogs-tv-es-de"),
                   ("create", "couchdogs-tv-plex"), ("start", "couchdogs-tv-plex")]
    assert ("stop", "couchdogs-tv-es-de", 15) in r.docker.calls
    assert ("forget", "couchdogs-tv-es-de") in r.padd.calls
    assert r.front() == "plex"
    assert r.padd.calls[-1] == ("front", "tv", "couchdogs-tv-plex", "long")


def test_app_over_budget_alone(r):
    # Review Focus 5: clear message, nothing else stopped.
    r.launch("es-de")
    before = list(r.docker.calls)
    with pytest.raises(runner_mod.RunnerError, match="needs 10 GB, budget is 8 GB"):
        r.launch("big", confirm_stop=True)
    assert [c for c in r.docker.calls[len(before):] if c[0] != "list"] == []
    assert r.docker.containers["couchdogs-tv-es-de"]["state"] == "running"


def test_launch_creates_app_home(r, tmp_path):
    # The runner's mount of DATA_DIR/apps (the autouse fixture points it at a tmp dir).
    apps = Path(runner_mod.APPS_DIR)
    assert not (apps / "es-de").exists()
    assert r.launch("es-de") == {"started": "es-de"}
    assert (apps / "es-de").is_dir()
    assert (apps / "es-de").stat().st_mode & 0o777 == 0o755
    assert r.chowned == [(apps / "es-de", 1000, 1000)]
    r.stop("es-de")
    # An existing folder is left alone (no chown, contents kept).
    (apps / "plex").mkdir()
    (apps / "plex" / "saves").write_text("x")
    assert r.launch("plex") == {"started": "plex"}
    assert r.chowned == [(apps / "es-de", 1000, 1000)]
    assert (apps / "plex" / "saves").read_text() == "x"


def test_launch_makes_the_folders_a_mount_target_needs_inside_the_home(r, env):
    steam = Path(runner_mod.APPS_DIR) / "steam"
    add_recipe(env, "steam",
               "id: steam\ntitle: Steam\nimage: couchdogs-steam:local\nmem_limit: 1g\n"
               "mounts: [{folder: games, target: /home/retro/.local/share/Steam/steamapps, "
               "read_only: false, optional: true}, {folder: bios, target: /bios, optional: true}]\n")
    # The home exists already: the folders inside it are still made.
    r.docker.images.add("couchdogs-steam:local")
    steam.mkdir()
    assert r.launch("steam") == {"started": "steam"}
    inside = [steam / ".local", steam / ".local/share", steam / ".local/share/Steam",
              steam / ".local/share/Steam/steamapps"]
    assert all(p.is_dir() for p in inside)
    assert [c for c in r.chowned if c[0] != steam] == [(p, 1000, 1000) for p in inside]
    assert not (steam / "bios").exists()


def test_launch_refuses_when_the_apps_folder_is_not_mounted(r, tmp_path, monkeypatch):
    monkeypatch.setattr(runner_mod, "APPS_DIR", str(tmp_path / "missing"))
    with pytest.raises(runner_mod.RunnerError, match="DATA_DIR/apps"):
        r.launch("es-de")
    assert not (tmp_path / "missing").exists()
    assert r.docker.named("create") == []


def test_a_home_that_cannot_be_made_stops_nothing(r, monkeypatch):
    r.launch("plex")
    def deny(path, uid, gid):
        raise PermissionError("no")
    monkeypatch.setattr(runner_mod.os, "chown", deny)
    with pytest.raises(runner_mod.RunnerError, match="cannot make"):
        r.launch("es-de", confirm_stop=True)  # 4g + 6g: plex would have to stop
    assert r.docker.named("stop") == []
    assert r.docker.containers["couchdogs-tv-plex"]["state"] == "running"


def test_copies_one_never_second_container(r):
    r.launch("es-de")
    r.launch("es-de")
    assert len(r.docker.named("create")) == 1
    # Running on another screen: refused, not a second copy.
    r.stop("es-de")
    r.docker.add("couchdogs-den-es-de", app_labels("es-de", 1000, screen="den"))
    with pytest.raises(runner_mod.RunnerError, match="already running"):
        r.launch("es-de")
    assert len(r.docker.named("create")) == 1


def test_a_busy_app_says_where_and_that_a_one_copy_app_has_no_own(r):
    r.docker.add("couchdogs-den-es-de", app_labels("es-de", 1000, screen="den"))
    with pytest.raises(runner_mod.RunnerBusy) as e:
        r.launch("es-de")
    assert e.value.busy == {"screen": "den", "title": "EmulationStation", "join": False, "own": False}
    # copies: one is refused even when a copy of its own is asked for.
    with pytest.raises(runner_mod.RunnerBusy):
        r.launch("es-de", own=True)
    assert r.docker.named("create") == []


def test_a_many_copies_app_needs_own_for_a_second_copy(r, env):
    add_recipe(env, "calc",
               "id: calc\ntitle: Calc\nimage: couchdogs-es-de:local\nmem_limit: 1g\ncopies: many\n")
    r.docker.add("couchdogs-den-calc", app_labels("calc", 1000, screen="den"))
    r.join_ok = lambda screen: screen == "den"
    with pytest.raises(runner_mod.RunnerBusy) as e:
        r.launch("calc")
    assert e.value.busy == {"screen": "den", "title": "Calc", "join": True, "own": True}
    assert r.docker.named("create") == []
    assert r.launch("calc", own=True) == {"started": "calc"}
    assert [c[1] for c in r.docker.named("create")] == ["couchdogs-tv-calc"]


def test_recovers_from_labels(env):
    # Review Focus 4: the runner restarts while an app runs.
    docker, screen, padd = FakeDocker(), FakeScreen(), FakePadd()
    docker.add("couchdogs-tv-es-de", app_labels("es-de", 1000, started=10))
    docker.add("couchdogs-tv-plex", app_labels("plex", 1001, started=20))
    screen.base = 1001
    r = runner_mod.Runner(env, docker, screen, padd, clock=Clock())
    assert r.front() == "plex"
    assert padd.calls[-1] == ("front", "tv", "couchdogs-tv-plex", "long")
    apps = {a["id"]: a for a in r.state()["apps"]}
    assert apps["es-de"]["running"] and apps["plex"]["front"]
    # The next appid skips the ones in use (1000, 1001), and fills a gap later.
    add_recipe(env, "tiny", "id: tiny\ntitle: Tiny\nimage: couchdogs-plex:local\nmem_limit: 1g\n")
    r.budget = 20 * GB
    r.launch("tiny")
    assert docker.containers["couchdogs-tv-tiny"]["labels"]["couchdogs.appid"] == "1002"
    r.stop("es-de")
    r.stop("tiny")
    r.launch("tiny")
    assert docker.containers["couchdogs-tv-tiny"]["labels"]["couchdogs.appid"] == "1000"


def test_recovery_without_baselayer_shows_the_shell(env):
    # The screen restarted too: nothing known in front, so the shell.
    docker, screen = FakeDocker(), FakeScreen()
    docker.add("couchdogs-tv-es-de", app_labels("es-de", 1000))
    r = runner_mod.Runner(env, docker, screen, FakePadd(), clock=Clock())
    assert r.front() is None
    r.reconcile()
    assert screen.base == SHELL_APPID


def test_reconcile_reapplies_lost_baselayer(r):
    # Review Focus 4: the screen restarts mid-run and comes back with no baselayer.
    r.launch("es-de")
    r.screen.up = False
    r.reconcile()  # screen down: nothing to set, no crash
    r.screen.up = True
    r.screen.base = None
    r.reconcile()
    assert r.screen.base == 1000
    r.go_home()
    r.screen.base = None
    r.reconcile()
    assert r.screen.base == SHELL_APPID


def test_reconcile_tags_windows(r):
    r.launch("es-de")
    r.screen.wins = [Window("0x1", "couchdogs-tv-shell", None),
                     Window("0x2", "couchdogs-tv-es-de", None),
                     Window("0x3", "", None)]
    r.reconcile()
    # The machine-less window goes to the app launched in the last 60 s.
    assert r.screen.tags == {"0x1": SHELL_APPID, "0x2": 1000, "0x3": 1000}
    r.screen.wins.append(Window("0x4", "", None))
    r.clock.now += 61
    r.reconcile()
    assert "0x4" not in r.screen.tags


def test_failed_tag_and_baselayer_are_logged(r, capsys):
    r.launch("es-de")
    r.screen.wins = [Window("0x2", "couchdogs-tv-es-de", None)]
    r.screen.tag = lambda *a: False
    r.screen.set_baselayer = lambda *a: False
    r.screen.base = None
    r.reconcile()
    err = capsys.readouterr().err
    assert "0x2" in err and "baselayer" in err


def test_stop_never_removes_volumes(r):
    r.launch("es-de")
    assert r.stop("es-de")["apps"]
    assert ("stop", "couchdogs-tv-es-de", 15) in r.docker.calls
    (remove,) = r.docker.named("remove")
    assert remove == ("remove", "couchdogs-tv-es-de", {})  # no v=/volumes flag
    assert ("forget", "couchdogs-tv-es-de") in r.padd.calls
    assert r.front() is None and r.screen.base == SHELL_APPID


def test_a_missing_local_image_says_install_it_from_the_store(r):
    # Ours are built, never pulled: a pull here could only fail on a registry.
    r.docker.images.discard("couchdogs-plex:local")
    with pytest.raises(runner_mod.RunnerError,
                       match="Plex is not installed: install it from the Store"):
        r.launch("plex")
    assert r.docker.named("pull") == [] and r.docker.named("create") == []
    assert r.front() is None


def test_a_launch_never_pulls_a_missing_image(r):
    # An image comes from the Store's install, which verifies it first; a
    # launch that pulled would hold the launch lock (and the TV's card) for
    # minutes on a cold image.
    r.budget = 20 * GB
    with pytest.raises(runner_mod.RunnerError, match="install it from the Store"):
        r.launch("big")
    assert r.docker.named("pull") == []


def test_stale_exited_container_is_replaced(r):
    r.docker.add("couchdogs-tv-es-de", app_labels("es-de", 1000), state="exited")
    assert r.launch("es-de") == {"started": "es-de"}
    assert [c[:2] for c in r.docker.calls if c[0] in ("remove", "create")] == [
        ("remove", "couchdogs-tv-es-de"), ("create", "couchdogs-tv-es-de")]


def test_unknown_app_and_docker_errors_are_runner_errors(r):
    with pytest.raises(runner_mod.RunnerError, match="no app"):
        r.launch("nope")

    def boom(*a, **kw):
        raise runner_mod.DockerError(500, "error gathering device information")
    r.docker.start = boom
    with pytest.raises(runner_mod.RunnerError, match="device information"):
        r.launch("es-de")
    assert "couchdogs-tv-es-de" not in r.docker.containers  # no half-started leftover
    assert r.front() is None


def test_two_presses_start_one_copy(r):
    entered, gate = threading.Event(), threading.Event()
    real_create = r.docker.create

    def slow_create(name, body):
        entered.set()
        gate.wait(5)
        return real_create(name, body)
    r.docker.create = slow_create
    results = []
    first = threading.Thread(target=lambda: results.append(r.launch("es-de")))
    first.start()
    assert entered.wait(5)  # the first launch holds the lock inside create
    second = threading.Thread(target=lambda: results.append(r.launch("es-de")))
    second.start()
    second.join(0.3)
    assert second.is_alive()  # waiting on the lock, not creating a copy
    gate.set()
    first.join(5)
    second.join(5)
    assert len(r.docker.named("create")) == 1
    assert sorted(results, key=str) == [{"front": "es-de"}, {"started": "es-de"}]


@pytest.fixture
def padd_server():
    got = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            got.append((self.path, json.loads(body)))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", got
    srv.shutdown()
    srv.server_close()


def test_padd_client_posts(padd_server):
    url, got = padd_server
    padd = runner_mod.PaddClient(url)
    padd.front("tv", "couchdogs-tv-es-de", "short")
    padd.forget("couchdogs-tv-es-de")
    assert got == [("/front", {"screen": "tv", "container": "couchdogs-tv-es-de", "gesture": "short",
                               "pads": "all"}),
                   ("/forget", {"container": "couchdogs-tv-es-de"})]


def test_padd_down_is_logged_not_raised(capsys):
    padd = runner_mod.PaddClient("http://127.0.0.1:9")
    padd.front("tv", "couchdogs-tv-shell", "short")
    padd.forget("x")
    assert "padd" in capsys.readouterr().err


def test_reconcile_during_launch_still_goes_home(r):
    # Review Focus 1: a launch blocked in a long pull holds the lock; the
    # front app crashing meanwhile must still bring the shell back.
    r.launch("es-de")
    r.docker.containers["couchdogs-tv-es-de"]["state"] = "exited"
    with r._launch_lock:
        r.reconcile()
        assert r.front() is None and r.screen.base == SHELL_APPID
        assert "couchdogs-tv-es-de" in r.docker.containers  # removal waits for the lock
    r.reconcile()
    assert "couchdogs-tv-es-de" not in r.docker.containers


def test_reconcile_does_not_send_a_fresh_launch_home(r):
    # The container list was read just before a launch made es-de the front.
    r.launch("es-de")
    r._home_if_front_gone({}, owner=True)
    assert r.front() == "es-de" and r.screen.base == 1000


def test_garbled_padd_reply_does_not_stop_reconcile(r, capsys):
    import socket
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)

    def garbage():
        for _ in range(4):
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            conn.recv(65536)
            conn.sendall(b"not http at all\r\n\r\n")
            conn.close()
    threading.Thread(target=garbage, daemon=True).start()
    try:
        r.padd = runner_mod.PaddClient(f"http://127.0.0.1:{srv.getsockname()[1]}")
        r.launch("es-de")
        r.docker.containers["couchdogs-tv-es-de"]["state"] = "exited"
        r.reconcile()
        assert r.front() is None and r.screen.base == SHELL_APPID
        assert "padd" in capsys.readouterr().err
    finally:
        srv.close()


def test_start_with_no_apps_fronts_the_shell(env):
    # Final review C1: padd routes nothing until it is told a front, so pads
    # were dead on Home after `up` until Guide was pressed.
    padd = FakePadd()
    runner_mod.Runner(env, FakeDocker(), FakeScreen(), padd, clock=Clock())
    assert padd.calls == [("front", "tv", "couchdogs-tv-shell", "short")]


def test_start_with_apps_but_shell_in_front_fronts_the_shell(env):
    docker, padd = FakeDocker(), FakePadd()
    docker.add("couchdogs-tv-es-de", app_labels("es-de", 1000))
    runner_mod.Runner(env, docker, FakeScreen(), padd, clock=Clock())
    assert padd.calls == [("front", "tv", "couchdogs-tv-shell", "short")]


def test_reconcile_resends_the_front(r):
    # padd restarted (it forgets the front) or the shell container was
    # recreated: every pass tells padd again, padd's identity check re-plugs.
    r.padd.calls.clear()
    r.reconcile()
    assert r.padd.calls == [("front", "tv", "couchdogs-tv-shell", "short")]
    r.launch("plex")
    r.padd.calls.clear()
    r.reconcile()
    assert r.padd.calls == [("front", "tv", "couchdogs-tv-plex", "long")]


def test_reconcile_resends_the_front_when_docker_fails(r):
    # Pads must keep working while the Docker list fails for a pass.
    def broken(labels):
        raise runner_mod.DockerError(0, "daemon not reachable")
    r.docker.list = broken
    r.padd.calls.clear()
    r.reconcile()
    assert r.padd.calls == [("front", "tv", "couchdogs-tv-shell", "short")]


def shown(r):
    return {a["id"]: a["shown"] for a in r.state()["apps"]}


def test_shown_only_once_gamescope_focuses_the_app(r):
    # The baselayer is set at launch, but the app's window can take many
    # seconds: the page keeps its start card up until Gamescope shows it.
    r.launch("es-de")
    assert shown(r)["es-de"] is False
    r.reconcile()
    assert shown(r)["es-de"] is False  # nothing focused yet
    r.screen.focus = 1000
    assert shown(r)["es-de"] is False  # state() reads the last pass, not X
    r.reconcile()
    # "big" is not installed here, so it is not on the home at all.
    assert shown(r) == {"es-de": True, "plex": False}


def test_state_does_not_read_the_screen(r):
    r.launch("es-de")
    r.screen.focus = 1000
    r.reconcile()
    reads = r.screen.focus_reads
    r.state()
    r.state()
    assert r.screen.focus_reads == reads


def test_shown_needs_the_app_in_front(r):
    r.launch("es-de")
    r.screen.focus = 1000
    r.reconcile()
    r.go_home()
    # Home just now: Gamescope still focuses es-de until the next pass.
    assert shown(r)["es-de"] is False


def test_switching_front_forgets_the_old_focus(r):
    # Back to an app within a second of leaving it: the cached focus from
    # before Home must not count as the app being shown again.
    r.launch("es-de")
    r.screen.focus = 1000
    r.reconcile()
    r.go_home()
    r.launch("es-de")
    assert shown(r)["es-de"] is False
    r.reconcile()
    assert shown(r)["es-de"] is True


def test_screen_down_is_not_shown(r):
    r.launch("es-de")
    r.screen.focus = 1000
    r.reconcile()
    r.screen.up = False
    r.reconcile()
    assert shown(r)["es-de"] is False


# --- The store (M7a): installed means the image is here ---------------------

def test_store_lists_the_catalogue_with_its_state(r):
    mark_installed(r, "es-de", "couchdogs-es-de:local")
    r.docker.images.discard("couchdogs-plex:local")  # never built here
    assert r.store() == {
        "apps": [
            # Watch before Play, as the store's rows, then by title.
            {"id": "plex", "title": "Plex", "icon": "/api/store/icon/plex",
             "about": "Your Plex server's films, shows and music", "kind": "watch",
             "uses": [], "size": 2 * GB, "measured": False, "state": "install",
             "progress": None, "error": None},
            {"id": "es-de", "title": "EmulationStation", "icon": "/api/store/icon/es-de",
             "about": "Retro games from your ROM folder", "kind": "play",
             "uses": [], "size": 6 * GB, "measured": False, "state": "installed",
             "progress": None, "error": None},
        ],
        # No STORE_INDEX in this test's env: said once, with the list kept.
        "store_error": "Store not set up",
    }


def test_an_installed_app_shows_its_image_size(r):
    # Docker's own figure for the image replaces the recipe's estimate; an app
    # not installed keeps the estimate.
    mark_installed(r, "es-de", "couchdogs-es-de:local")
    r.docker.image_sizes["couchdogs-es-de:local"] = 3_400_000_000
    r.docker.images.discard("couchdogs-plex:local")
    apps = {a["id"]: a for a in r.store()["apps"]}
    assert (apps["es-de"]["size"], apps["es-de"]["measured"]) == (3_400_000_000, True)
    assert (apps["plex"]["size"], apps["plex"]["measured"]) == (2 * GB, False)


def test_a_removed_image_falls_back_to_the_estimate(r):
    mark_installed(r, "es-de", "couchdogs-es-de:local")
    r.docker.image_sizes["couchdogs-es-de:local"] = 3_400_000_000
    r.store()
    r.docker.images.discard("couchdogs-es-de:local")
    apps = {a["id"]: a for a in r.store()["apps"]}
    assert (apps["es-de"]["size"], apps["es-de"]["measured"]) == (6 * GB, False)


def test_a_rebuilt_build_folder_shows_as_an_update(r):
    # The image is here, but from another source: Update, not Installed.
    r.docker.image_labels["couchdogs-es-de:local"] = {install.SOURCE_LABEL: "0" * 64}
    apps = {a["id"]: a for a in r.store()["apps"]}
    assert apps["es-de"]["state"] == "update"


def test_install_queues_one_build_for_two_presses(r):
    assert r.install("es-de") == {"queued": "es-de"}
    assert r.install("es-de") == {"queued": "es-de"}
    apps = {a["id"]: a for a in r.store()["apps"]}
    assert apps["es-de"]["state"] == "waiting" and apps["es-de"]["progress"] is None


def test_install_refuses_without_disk_space(r, env):
    free = SimpleNamespace(f_bavail=1024, f_frsize=1024)  # 1 MB
    r.installer = install.Installer(env, r.docker, run=FakeBuild(),
                                    statvfs=lambda path: free, start=lambda fn: None)
    with pytest.raises(install.InstallError) as e:
        r.install("es-de")
    assert e.value.code == 507 and "not enough disk space" in str(e.value)


def test_install_of_an_unknown_or_storeless_app_is_a_runner_error(r):
    with pytest.raises(runner_mod.RunnerError, match="no app 'nope'"):
        r.install("nope")
    with pytest.raises(runner_mod.RunnerError, match="Big is not in the Store"):
        r.install("big")  # a recipe without a store block


def test_remove_takes_the_image_and_the_app_leaves_the_home(r):
    assert r.remove_app("es-de") == {"removed": "es-de"}
    assert r.docker.named("remove_image") == [("remove_image", "couchdogs-es-de:local")]
    # The image only: no container, volume, profile or household folder.
    assert [c[0] for c in r.docker.calls if c[0] in ("stop", "remove")] == []
    assert "es-de" not in {a["id"] for a in r.state()["apps"]}


def test_remove_of_an_image_already_gone_is_not_an_error(r):
    # It was removed on another screen between two polls of the store: what
    # was asked for is true.
    r.docker.images.discard("couchdogs-es-de:local")
    assert r.remove_app("es-de") == {"removed": "es-de"}
    assert r.docker.named("remove_image") == []


def test_remove_of_an_image_the_daemon_lost_is_still_removed(r, capsys):
    # A 404 on the delete is the same as an image that was already gone (the
    # inspect and the delete are two calls, and the image can go between).
    def gone(image):
        raise runner_mod.DockerError(404, "No such image: " + image)
    r.docker.remove_image = gone
    assert r.remove_app("es-de") == {"removed": "es-de"}
    assert "failed" in capsys.readouterr().err


def test_remove_of_an_image_a_closing_container_hugs_is_409_and_plain(r, capsys):
    # Docker's conflict names a container id, which the household must never
    # see: it gets a plain sentence, the log gets the detail.
    def conflict(image):
        raise runner_mod.DockerError(
            409, "conflict: unable to delete 6f3d9a (cannot be forced) - image is in use by "
                 "stopped container 9a1b7c")
    r.docker.remove_image = conflict
    with pytest.raises(runner_mod.StoreBusy) as e:
        r.remove_app("es-de")
    assert str(e.value) == "EmulationStation is still closing, try again in a moment"
    err = capsys.readouterr().err
    assert "9a1b7c" in err and "9a1b7c" not in str(e.value)


def test_remove_when_docker_fails_is_a_runner_error_without_its_text(r, capsys):
    # A daemon failure is not something the household can act on, so it is no
    # 409 and no Docker text: 400 with a plain sentence, the detail logged.
    def broken(image):
        raise runner_mod.DockerError(500, "error gathering device information")
    r.docker.remove_image = broken
    with pytest.raises(runner_mod.RunnerError) as e:
        r.remove_app("es-de")
    assert not isinstance(e.value, runner_mod.StoreBusy)
    assert str(e.value) == "EmulationStation could not be removed (see the runner log)"
    assert "device information" in capsys.readouterr().err


def test_remove_refuses_while_the_app_runs_on_any_screen(r):
    # A device screen, not the TV: the store is the household's, so an app
    # running anywhere keeps its image.
    r.docker.add("couchdogs-den-es-de", app_labels("es-de", 1000, screen="den"))
    with pytest.raises(runner_mod.StoreBusy, match="EmulationStation is running on screen 'den'"):
        r.remove_app("es-de")
    assert "couchdogs-es-de:local" in r.docker.images
    assert r.docker.named("remove_image") == []


def test_remove_refuses_while_the_app_installs(r):
    r.docker.images.discard("couchdogs-plex:local")
    r.install("plex")
    with pytest.raises(runner_mod.StoreBusy, match="Plex is installing"):
        r.remove_app("plex")
    assert r.docker.named("remove_image") == []


def test_remove_of_an_unknown_or_storeless_app_is_a_runner_error(r):
    with pytest.raises(runner_mod.RunnerError, match="no app 'nope'"):
        r.remove_app("nope")
    with pytest.raises(runner_mod.RunnerError, match="Big is not in the Store"):
        r.remove_app("big")
    assert r.docker.named("remove_image") == []


def test_store_does_not_dress_a_docker_failure_as_a_400(r):
    # The API answers 500 for anything that is not a RunnerError: a daemon
    # problem is the runner's, not something the household can fix.
    def broken(image):
        raise runner_mod.DockerError(0, "daemon not reachable")
    r.docker.image_inspect = broken
    with pytest.raises(runner_mod.DockerError):
        r.store()


def test_a_recipe_whose_build_folder_is_gone_says_so_before_a_press(r, env):
    # Review Focus 5: the folder can go with a repo edit. The home's errors
    # line says it where the other broken recipes are said, and the store
    # keeps the card as failed with that reason (so Remove is still offered).
    mark_installed(r, "es-de", "couchdogs-es-de:local")
    # A redistribute: false app builds from the index's cached folder now.
    shutil.rmtree(Path(env["STATE_DIR"]) / "store" / "build" / "plex")
    assert any("plex: build folder 'plex' is missing" in e for e in r.state()["errors"])
    apps = {a["id"]: a for a in r.store()["apps"]}
    assert apps["plex"]["state"] == "failed"
    assert apps["plex"]["error"].startswith("plex: build folder 'plex' is missing")
    assert apps["es-de"]["state"] == "installed"  # the rest of the store works
    with pytest.raises(install.InstallError) as e:
        r.install("plex")
    assert e.value.code == 400


def test_remove_cannot_take_the_image_from_under_a_launch(r):
    # A launch holds the budget lock from before it decides what to stop until
    # its container runs; a Remove waits for it instead of deleting the image
    # the launch is about to use.
    r.budget = 20 * GB
    entered, gate = threading.Event(), threading.Event()
    real_create = r.docker.create

    def slow_create(name, body):
        entered.set()
        gate.wait(5)
        return real_create(name, body)
    r.docker.create = slow_create
    launched = []
    launch = threading.Thread(target=lambda: launched.append(r.launch("plex")))
    launch.start()
    assert entered.wait(5)  # the launch holds the lock inside create
    refused = []

    def remove():
        try:
            r.remove_app("plex")
        except runner_mod.StoreBusy as e:
            refused.append(str(e))
    remover = threading.Thread(target=remove)
    remover.start()
    remover.join(0.3)
    assert remover.is_alive()  # waiting for the lock, not deleting the image
    gate.set()
    launch.join(5)
    remover.join(5)
    assert launched == [{"started": "plex"}]
    assert refused == ["Plex is running on the TV: close it first"]
    assert "couchdogs-plex:local" in r.docker.images
    assert r.docker.named("remove_image") == []


def test_a_launch_that_lost_its_image_under_the_lock_stops_nothing(r):
    # The launch checked its image, then another screen's Remove took it, then
    # the launch got the lock. It must stop nothing (it would have stopped
    # es-de for room) and say the app is not installed.
    r.launch("es-de")  # 6g of the 8g budget: plex would have to stop it
    checked, refused = threading.Event(), []
    real_inspect = r.docker.image_inspect

    def inspect(image):
        if image == "couchdogs-plex:local":
            checked.set()
        return real_inspect(image)
    r.docker.image_inspect = inspect

    def launch_plex():
        try:
            r.launch("plex")
        except runner_mod.RunnerError as e:
            refused.append(str(e))
    with r._budget_lock:  # the launch's image check happens, then it waits here
        launch = threading.Thread(target=launch_plex)
        launch.start()
        assert checked.wait(5)
        r.docker.images.discard("couchdogs-plex:local")
    launch.join(5)
    assert refused == ["Plex is not installed: install it from the Store"]
    assert r.docker.named("stop") == [] and r.docker.named("remove") == []
    assert [c[1] for c in r.docker.named("create")] == ["couchdogs-tv-es-de"]
    assert r.docker.containers["couchdogs-tv-es-de"]["state"] == "running"
    assert r.front() == "es-de"


# --- A screen restart (ADR 0016) -------------------------------------------
# A GPU reset ends Gamescope, and every app on that screen loses its display
# with it. The app in front comes back at its own start (ES-DE's menu, never
# the game that was running), once per REOPEN_EVERY per app, so an app that
# resets the GPU on every start cannot loop.

def sync_reopen(r):
    r._start = lambda fn: fn()  # the reopen runs inline, not on a thread


def gpu_reset(r, app="es-de"):
    """Gamescope dies, its app with it; a pass sees both gone."""
    r.screen.up = False
    r.docker.containers[f"couchdogs-tv-{app}"]["state"] = "exited"
    r.reconcile()


def screen_back(r):
    """A fresh Gamescope: up, with no baselayer set yet."""
    r.screen.up = True
    r.screen.base = None
    r.reconcile()


def test_front_app_comes_back_after_a_screen_restart(r, capsys):
    sync_reopen(r)
    r.launch("es-de")
    gpu_reset(r)
    assert r.front() is None
    screen_back(r)
    assert r.front() == "es-de" and r.screen.base == 1000
    assert len(r.docker.named("create")) == 2
    assert "opening es-de again after a screen restart" in capsys.readouterr().err


def test_screen_back_before_the_app_was_seen_gone(r):
    # Gamescope restarted between two passes (screen never seen down); the app
    # died with the old one and is noticed a pass later.
    sync_reopen(r)
    r.launch("es-de")
    r.screen.base = None
    r.reconcile()
    r.docker.containers["couchdogs-tv-es-de"]["state"] = "exited"
    r.reconcile()
    r.reconcile()
    assert r.front() == "es-de"


def test_an_app_that_quits_on_its_own_stays_closed(r):
    sync_reopen(r)
    r.launch("es-de")
    r.docker.containers["couchdogs-tv-es-de"]["state"] = "exited"
    r.reconcile()
    r.reconcile()
    assert r.front() is None and len(r.docker.named("create")) == 1


def test_reopen_once_per_app_per_window(r, capsys):
    sync_reopen(r)
    r.launch("es-de")
    gpu_reset(r)
    screen_back(r)
    r.clock.now += 60
    gpu_reset(r)
    screen_back(r)
    assert r.front() is None and len(r.docker.named("create")) == 2
    assert "not opening es-de again" in capsys.readouterr().err
    r.launch("es-de")
    r.clock.now += runner_mod.REOPEN_EVERY
    gpu_reset(r)
    screen_back(r)
    assert r.front() == "es-de"


def test_a_choice_made_while_the_screen_was_down_wins(r):
    sync_reopen(r)
    r.launch("es-de")
    gpu_reset(r)
    r.screen.up = True
    r.screen.base = None
    r.launch("plex")
    r.reconcile()
    assert r.front() == "plex"
    assert [c[1] for c in r.docker.named("create")] == ["couchdogs-tv-es-de", "couchdogs-tv-plex"]


def test_a_failed_reopen_is_logged_not_raised(r, capsys):
    sync_reopen(r)
    r.launch("es-de")
    gpu_reset(r)
    # Its image went away meanwhile (a Remove from the store).
    r.docker.images.discard("couchdogs-es-de:local")
    screen_back(r)
    assert r.front() is None
    assert "could not open es-de again" in capsys.readouterr().err


def test_a_reopen_that_waited_does_not_override_the_players_choice(r, capsys):
    # The reopen runs on its own thread and waits for the launch lock, maybe
    # behind the player's own launch: once it gets the lock, it looks again.
    later = []
    r._start = later.append
    r.launch("es-de")
    gpu_reset(r)
    screen_back(r)
    assert len(later) == 1
    r.launch("plex")
    later[0]()
    assert r.front() == "plex"
    err = capsys.readouterr().err
    assert "not opening es-de again: plex is in front" in err
    assert "could not open es-de again" not in err
    assert [c[1] for c in r.docker.named("create")] == ["couchdogs-tv-es-de", "couchdogs-tv-plex"]


def test_a_failed_xprop_is_not_a_screen_restart(r):
    # An xprop that times out answers nothing, which must not read as a fresh
    # Gamescope: the player quit this app, it stays closed.
    sync_reopen(r)
    r.launch("es-de")
    r.screen.xprop_fails = True
    r.docker.containers["couchdogs-tv-es-de"]["state"] = "exited"
    r.reconcile()
    r.screen.xprop_fails = False
    r.reconcile()
    assert r.front() is None and len(r.docker.named("create")) == 1



def test_an_app_that_outlived_its_screen_is_stopped_and_reopened(r, capsys):
    # Gamescope restarted but the app did not die with it (Plex on the
    # handheld, 2026-11-16): it runs on with no window, so its baselayer gave a
    # black screen at every reconnect. A fresh screen stops it, then reopens it.
    sync_reopen(r)
    r.launch("plex")
    r.clock.now += runner_mod.STARTING_WINDOW + 1
    screen_back(r)
    r.reconcile()
    err = capsys.readouterr().err
    assert "couchdogs-tv-plex started before its screen, stopping it" in err
    assert ("stop", "couchdogs-tv-plex", 15) in r.docker.calls
    assert r.front() == "plex"
    assert len(r.docker.named("create")) == 2


def test_an_app_behind_that_outlived_its_screen_is_stopped_not_reopened(r):
    sync_reopen(r)
    r.launch("plex")
    r.go_home()
    r.clock.now += runner_mod.STARTING_WINDOW + 1
    screen_back(r)
    r.reconcile()
    assert "couchdogs-tv-plex" not in r.docker.containers
    assert r.front() is None and len(r.docker.named("create")) == 1


def test_an_app_launched_just_now_on_a_fresh_screen_stays(r):
    # A launch on a screen that just came up: its app is not stale.
    sync_reopen(r)
    r.launch("plex")
    screen_back(r)
    r.reconcile()
    assert ("stop", "couchdogs-tv-plex", 15) not in r.docker.calls
    assert r.front() == "plex"


LIB_RECIPE = """
id: lib
title: Library app
image: couchdogs-es-de:local
mem_limit: 1g
mounts:
  - {folder: bios, target: /bios}
  - {folder: roms, target: /ROMs, systems: true}
"""


@pytest.fixture
def lib_r(r, tmp_path):
    """The runner with an app that mounts the library; gamecube is a link to
    a folder outside the library that the runner cannot see."""
    add_recipe(r.env, "lib", LIB_RECIPE)
    view = tmp_path / "library-view"
    (view / "bios").mkdir(parents=True)
    (view / "roms" / "n64").mkdir(parents=True)
    (view / "roms" / "gamecube").symlink_to("/mnt/elsewhere/gc")
    r.env.update({"LIBRARY_DIR": "/srv/library", "LIBRARY_LIST_DIR": str(view),
                  "ROMS_LIST_DIR": str(view / "roms"),
                  "ALIASES": str(Path(__file__).parent.parent / "rom-aliases")})
    return r


def refuse(r, sources):
    """docker create refuses the first listed bind source that is still mounted."""
    real = r.docker.create

    def create(name, body):
        for m in body["HostConfig"]["Mounts"]:
            if m["Type"] == "bind" and m["Source"] in sources:
                r.docker.calls.append(("refused", name, m["Source"]))
                raise runner_mod.DockerError(400, 'invalid mount config for type "bind": '
                                             f'bind source path does not exist: {m["Source"]}')
        return real(name, body)
    r.docker.create = create


def test_refused_system_link_is_dropped_and_the_app_starts(lib_r, capsys):
    refuse(lib_r, {"/mnt/elsewhere/gc"})
    assert lib_r.launch("lib") == {"started": "lib"}
    body = lib_r.docker.named("create")[-1][2]
    targets = [m["Target"] for m in body["HostConfig"]["Mounts"] if m["Type"] == "bind"]
    assert "/ROMs/gc" not in targets and "/ROMs/n64" in targets and "/bios" in targets
    assert len(lib_r.docker.named("refused")) == 1
    err = capsys.readouterr().err
    assert "roms/gc: /mnt/elsewhere/gc does not exist on the host, not mounted" in err


def test_refused_required_override_names_the_setting(lib_r):
    lib_r.env["BIOS_DIR"] = "/srv/bios-elsewhere"
    refuse(lib_r, {"/srv/bios-elsewhere"})
    with pytest.raises(runner_mod.RunnerError, match="BIOS_DIR is /srv/bios-elsewhere, which does not exist"):
        lib_r.launch("lib")
    assert lib_r.docker.named("create") == []
    assert "couchdogs-tv-lib" not in lib_r.docker.containers


def test_other_create_errors_still_fail_the_launch(lib_r):
    def boom(name, body):
        raise runner_mod.DockerError(400, "bind source path does not exist: /data/apps/lib")
    lib_r.docker.create = boom
    with pytest.raises(runner_mod.RunnerError, match="/data/apps/lib"):
        lib_r.launch("lib")


# Blank TV watchdog: the home is the front, the baselayer is the shell's, yet
# Gamescope focuses nothing, so HDMI stays off. The screen restart heals it.

def blank_tv(r):
    r._start = lambda fn: fn()
    r.docker.add("couchdogs-tv-shell", {"couchdogs.screen": "tv"})
    r.reconcile()  # sets the baselayer on a fresh screen
    assert r.screen.base == SHELL_APPID and r.screen.focus is None


def passes(r, seconds, step=1):
    for _ in range(int(seconds / step)):
        r.clock.now += step
        r.reconcile()


def test_blank_home_restarts_the_screen(r):
    blank_tv(r)
    passes(r, runner_mod.BLANK_AFTER - 2)
    assert r.docker.named("restart") == []
    passes(r, 3)
    assert r.docker.named("restart") == [("restart", runner_mod.TV_SCREEN)]
    # Gamescope's own focus dump lands in the screen's log before the heal.
    dumps = [c for c in r.docker.named("exec") if c[1] == runner_mod.TV_SCREEN]
    assert len(dumps) == 1 and "gamescopectl focus_info" in dumps[0][2][-1]


def test_blank_again_soon_after_restarts_the_screen_again_up_to_the_cap(r):
    blank_tv(r)
    passes(r, runner_mod.BLANK_AFTER + 1)
    r.screen.up = False  # the screen restart
    r.reconcile()
    r.screen.up = True
    passes(r, runner_mod.BLANK_AFTER * (runner_mod.BLANK_SCREEN_MAX + 2), step=1)
    restarts = [c[1] for c in r.docker.named("restart")]
    # A kiosk restart never lit the TV: only the screen is restarted, then it waits.
    assert restarts == [runner_mod.TV_SCREEN] * runner_mod.BLANK_SCREEN_MAX
    # Past BLANK_SCREEN_EVERY the screen gets another go.
    passes(r, runner_mod.BLANK_SCREEN_EVERY, step=runner_mod.BLANK_AFTER)
    assert len(r.docker.named("restart")) > runner_mod.BLANK_SCREEN_MAX


def test_home_on_screen_is_left_alone(r):
    blank_tv(r)
    r.screen.focus = SHELL_APPID
    passes(r, 200)
    assert r.docker.named("restart") == []


def test_blank_timer_resets_when_the_home_shows(r):
    blank_tv(r)
    passes(r, runner_mod.BLANK_AFTER - 5)
    r.screen.focus = SHELL_APPID
    passes(r, 2)
    r.screen.focus = None
    passes(r, runner_mod.BLANK_AFTER - 5)
    assert r.docker.named("restart") == []


def test_an_app_in_front_is_not_a_blank_home(r):
    blank_tv(r)
    r.launch("es-de")  # focus stays None: the app has no window yet
    # Inside the unshown grace an app in front is not the blank home: the
    # watchdog stops it (and its notice says why) before BLANK_AFTER x 2.
    passes(r, runner_mod.UNSHOWN_AFTER - 5)
    assert r.docker.named("restart") == []


def test_device_screens_have_no_blank_watchdog(env, apps_dir):
    docker, screen, clock = FakeDocker(), FakeScreen(), Clock()
    run = runner_mod.Runner(env, docker, screen, FakePadd(), clock=clock, screen_id="d1")
    run.installer = fake_installer(env, docker)
    run._start = lambda fn: fn()
    docker.add("couchdogs-d1-shell", {"couchdogs.screen": "d1"})
    run.reconcile()
    for _ in range(200):
        clock.now += 1
        run.reconcile()
    assert docker.named("restart") == []


# --- Icons, the store's own line, and pulled app states (ADR 0030) -----------

def icon_file(r, app_id: str, name: str, data: bytes = b"<svg/>") -> Path:
    path = Path(r.env["STATE_DIR"]) / "store" / "icons" / app_id / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_an_icon_comes_from_the_cache_by_id_and_type(r):
    icon_file(r, "plex", "plex.svg")
    assert r.icon("plex") == (b"<svg/>", "image/svg+xml")
    # The type is the extension the index entry names.
    path = Path(r.env["STATE_DIR"]) / "store" / "index.json"
    index = json.loads(path.read_text())
    next(a for a in index["apps"] if a["id"] == "plex")["icon"] = "plex.png"
    path.write_text(json.dumps(index))
    icon_file(r, "plex", "plex.png", b"\x89PNG")
    assert r.icon("plex") == (b"\x89PNG", "image/png")


def test_an_icon_of_an_app_the_index_does_not_list_is_none(r):
    icon_file(r, "plex", "plex.svg")
    # The id never becomes a path: only ids in the index are looked up.
    assert r.icon("../etc/passwd") is None
    assert r.icon("nope") is None
    assert r.icon("plex/../plex") is None


def test_an_icon_missing_from_the_cache_is_none(r):
    assert r.icon("plex") is None


def test_the_store_carries_the_last_fetches_household_line(r, monkeypatch):
    # A token and an index, or the fetch never reaches cosign at all.
    (Path(r.env["STATE_DIR"]) / "store-token").write_text("a-token\n")
    r.storeindex.host, r.storeindex.repo = "ghcr.io", "acme/couchdogs-store-index"

    def refuse(token):
        raise storeindex_mod.VerifyError(storeindex_mod.SIGNATURE)
    monkeypatch.setattr(r.storeindex, "_fetch", refuse)
    assert r.storeindex.refresh(force=True) == storeindex_mod.SIGNATURE
    assert r.store()["store_error"] == storeindex_mod.SIGNATURE


def test_a_pull_app_shows_installed_only_on_the_index_source(r, env):
    source = "e" * 64
    image = "ghcr.io/x/big@sha256:" + "b" * 64
    add_recipe(env, "big", f"id: big\ntitle: Big\nimage: {image}\nmem_limit: 1g\n"
                           "store: {about: Big, kind: watch, size: 1g}\n", source=source)
    r.docker.images.add(image)
    r.docker.image_labels[image] = {"couchdogs.source": source}
    big = {a["id"]: a for a in r.store()["apps"]}["big"]
    assert big["state"] == "installed"
    r.docker.image_labels[image] = {"couchdogs.source": "f" * 64}
    big = {a["id"]: a for a in r.store()["apps"]}["big"]
    assert big["state"] == "update"
    # A build app keeps comparing with the runner's own hash of the files.
    mark_installed(r, "es-de", "couchdogs-es-de:local")
    es = {a["id"]: a for a in r.store()["apps"]}["es-de"]
    assert es["state"] == "installed"


# --- Freezing the apps nobody can see (ADR 0037) ----------------------------

def frozen(r, name="couchdogs-tv-es-de"):
    return r.docker.containers[name]["state"] == "paused"


def tile(r, app_id):
    return {a["id"]: a for a in r.state()["apps"]}[app_id]


class StateAtFront(FakePadd):
    """Notes the container's state each time padd is told it is in front: padd
    plugs the pads with docker exec, which Docker refuses on a frozen app."""

    def __init__(self, docker, name):
        super().__init__()
        self.docker, self.name, self.state_at_front = docker, name, []

    def front(self, screen, container, gesture, pads="all"):
        if container == self.name:
            self.state_at_front.append(self.docker.containers[container]["state"])
        super().front(screen, container, gesture, pads)


def test_an_app_alone_behind_the_shell_is_frozen_after_10_s(r):
    r.someone_looks = lambda: False
    r.launch("es-de")
    r.go_home()
    r.reconcile()
    r.clock.now += runner_mod.FREEZE_AFTER - 1
    r.reconcile()
    assert frozen(r) is False  # Home and straight back must cost nothing
    r.clock.now += 1
    r.reconcile()
    assert frozen(r) is True
    assert r.docker.named("pause") == [("pause", "couchdogs-tv-es-de")]
    # It is still a running app: only frozen.
    assert tile(r, "es-de")["running"] is True and tile(r, "es-de")["paused"] is True


def test_an_app_behind_the_front_is_frozen_whoever_looks(r):
    # Seen is the app in front: an app behind it is out of sight even on a
    # screen somebody is looking at (YouTube left behind the TV's home).
    r.someone_looks = lambda: True
    r.launch("es-de")
    r.go_home()
    r.reconcile()
    r.clock.now += runner_mod.FREEZE_AFTER
    r.reconcile()
    assert frozen(r) is True


def test_coming_back_within_10_s_starts_the_count_again(r):
    r.launch("es-de")
    r.go_home()
    r.reconcile()
    r.clock.now += runner_mod.FREEZE_AFTER - 1
    r.launch("es-de")
    r.reconcile()  # seen: the count is dropped
    r.go_home()
    r.clock.now += 1
    r.reconcile()
    r.clock.now += runner_mod.FREEZE_AFTER - 1
    r.reconcile()
    assert frozen(r) is False


def test_an_app_being_stopped_is_never_frozen(r):
    # A stop waits up to its 15 s grace while the app writes its config:
    # freezing it half way would cut that short.
    r.launch("es-de")
    r.go_home()
    r.reconcile()
    r.clock.now += runner_mod.FREEZE_AFTER
    with runner_mod.closing("couchdogs-tv-es-de"):
        r.reconcile()
        assert frozen(r) is False
    r.reconcile()  # the count starts again after the stop
    assert frozen(r) is False


def test_a_frozen_app_is_unfrozen_before_it_is_in_front_and_before_padd(r):
    r.someone_looks = lambda: False
    r.launch("es-de")
    r.go_home()
    r.reconcile()  # the 1 s pass that sees it behind
    r.clock.now += runner_mod.FREEZE_AFTER
    r.reconcile()
    assert frozen(r)
    # padd plugs a pad into the front app with docker exec: the app must be
    # running again before padd hears the front.
    r.padd = StateAtFront(r.docker, "couchdogs-tv-es-de")
    assert r.launch("es-de") == {"front": "es-de"}
    assert r.padd.state_at_front == ["running"]
    assert r.docker.named("unpause") == [("unpause", "couchdogs-tv-es-de")]
    assert tile(r, "es-de")["paused"] is False


def test_a_frozen_app_is_unfrozen_before_it_is_stopped(r):
    r.someone_looks = lambda: False
    r.launch("es-de")
    r.go_home()
    r.reconcile()
    r.clock.now += runner_mod.FREEZE_AFTER
    r.reconcile()
    assert frozen(r)
    r.stop("es-de")
    # Docker refuses remove on a frozen container, and the app must write its
    # config on the way out: unpause first.
    order = [c[0] for c in r.docker.calls if c[:2] in (("unpause", "couchdogs-tv-es-de"),
                                                       ("stop", "couchdogs-tv-es-de"))]
    assert order == ["unpause", "stop"]
    assert "couchdogs-tv-es-de" not in r.docker.containers


def test_a_restarted_runner_finds_a_frozen_app_in_front_and_unfreezes_it(r, env):
    # The front comes from the screen's baselayer, the freeze from Docker:
    # nothing in memory survives the restart.
    docker, screen, padd, clock = r.docker, r.screen, r.padd, r.clock
    docker.add("couchdogs-tv-es-de", app_labels("es-de", 1000), state="paused")
    screen.base = 1000
    again = runner_mod.Runner(env, docker, screen, padd, clock=clock)
    again.installer = r.installer
    assert again.front() == "es-de"
    assert frozen(again) is False  # padd gets the pads in
    assert tile(again, "es-de")["paused"] is False


def test_a_restarted_runner_keeps_a_frozen_app_frozen_until_needed(r, env):
    docker, screen, padd, clock = r.docker, r.screen, r.padd, r.clock
    docker.add("couchdogs-tv-es-de", app_labels("es-de", 1000), state="paused")
    screen.base = SHELL_APPID
    again = runner_mod.Runner(env, docker, screen, padd, clock=clock)
    again.installer = r.installer
    again.someone_looks = lambda: False
    again.reconcile()
    assert frozen(again) is True  # nobody is looking: leave it as it was
    assert tile(again, "es-de")["running"] is True and tile(again, "es-de")["paused"] is True
    again.launch("es-de")  # a launch is what wakes it
    assert frozen(again) is False and again.front() == "es-de"


def test_the_app_in_front_of_the_tv_is_never_frozen(r):
    # The TV's own screen is always seen: nobody streams it, it is on the wall.
    r.someone_looks = lambda: False
    r.launch("plex")
    for _ in range(3):
        r.clock.now += runner_mod.FREEZE_AFTER
        r.reconcile()
    assert frozen(r, "couchdogs-tv-plex") is False


def test_thaw_wakes_only_the_front_and_restarts_its_count(r, env):
    device = "d0123456789ab"
    dev = runner_mod.Runner(env, r.docker, r.screen, r.padd, clock=r.clock, screen_id=device)
    dev.installer = r.installer
    dev.someone_looks = lambda: False
    dev.budget = 16 * 1024**3  # room for both
    dev.launch("plex")
    dev.launch("es-de")  # plex behind it
    dev.reconcile()
    r.clock.now += runner_mod.FREEZE_AFTER
    dev.reconcile()
    assert frozen(dev, f"couchdogs-{device}-es-de") and frozen(dev, f"couchdogs-{device}-plex")
    dev.thaw()  # somebody is about to see that screen
    assert not frozen(dev, f"couchdogs-{device}-es-de")
    assert frozen(dev, f"couchdogs-{device}-plex")  # behind: still out of sight
    # The watcher is not known yet: the next pass must not freeze it straight back.
    dev.reconcile()
    r.clock.now += runner_mod.FREEZE_AFTER - 1
    dev.reconcile()
    assert not frozen(dev, f"couchdogs-{device}-es-de")


def test_a_frozen_container_is_recognised_from_the_list(r):
    # Docker reports "paused" in State; the Status line says it too. Either
    # way the app is frozen, not gone.
    assert runner_mod.is_paused({"State": "paused"})
    assert runner_mod.is_paused({"State": "running", "Status": "Up 2 hours (Paused)"})
    assert not runner_mod.is_paused({"State": "running", "Status": "Up 1 second"})
    assert not runner_mod.is_paused({"State": "exited"})
