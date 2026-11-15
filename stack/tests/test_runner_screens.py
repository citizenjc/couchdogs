"""A screen of its own per remote device (M6a Task 10): stack/runner/screens.py.

The fake Docker here answers the way the real one does for this code:
starting a screen container makes its PipeWire socket appear (the entry
script binds it), and `docker exec couchdogs-screen-D` is where focus
happens, because the runner has no X11 socket of a device screen mounted.
"""
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import api
import runner as runner_mod
import screens as screens_mod
import spec
from test_runner import RECIPES, FakeDocker as BaseDocker, FakePadd, FakeScreen, app_labels

DEVICE = "d0123456789ab"
GB = 1024**3
SOCKET = "/run/couchdogs-screens"


class Clock:
    """Fake wall clock: sleep moves it instead of waiting."""

    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Docker(BaseDocker):
    """FakeDocker plus the two things a device screen uses: PipeWire on start
    and `docker exec` (focus and the readiness check)."""

    def __init__(self, root: Path):
        super().__init__()
        self.root = root
        self.exec_output = 'node.name = "gamescope"\n'
        self.execs = []

    def exec(self, name, cmd, user="root", timeout=30):
        self.execs.append((name, list(cmd)))
        if cmd[:2] == ["pw-cli", "ls"]:
            return 0, self.exec_output
        return 0, ""

    def start(self, name):
        super().start(name)
        if name.startswith("couchdogs-screen-"):
            sock = self.root / name.removeprefix("couchdogs-screen-") / "run/pipewire-0"
            sock.parent.mkdir(parents=True, exist_ok=True)
            sock.write_text("")


@pytest.fixture
def env(tmp_path: Path):
    rdir = tmp_path / "recipes"
    rdir.mkdir()
    for rid, text in RECIPES.items():
        (rdir / f"{rid}.yaml").write_text(text)
    return {
        "RECIPES_DIR": str(rdir),
        "COUCHDOGS_DATA": "/srv/couchdogs/data",
        "COUCHDOGS_DIR": "/srv/couchdogs/stack",
        "COUCHDOGS_MEM_BUDGET": "8g",
        "RENDER_NODE": "/dev/dri/renderD128",
        "SHELL_MEM_LIMIT": "2g",
        "SCREEN_IDLE_MINUTES": "30",
        "SCREENS_DIR": str(tmp_path / "screens"),
    }


@pytest.fixture
def docker(env):
    return Docker(Path(env["SCREENS_DIR"]))


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def padd():
    return FakePadd()


@pytest.fixture
def screens(env, docker, padd, clock):
    return screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep)


def created(docker):
    return {c[1]: c[2] for c in docker.named("create")}


def subpaths(body):
    return {(m["Source"], (m.get("VolumeOptions") or {}).get("Subpath"), m["Target"])
            for m in body["HostConfig"]["Mounts"]}


def test_open_screen_starts_screen_and_shell(screens, docker, env):
    got = screens.open(DEVICE, 1280, 720, 60)
    assert got == {"screen": DEVICE, "pipewire": f"{SOCKET}/{DEVICE}/run/pipewire-0"}
    # The volume subpaths have to exist: Docker refuses a subpath it cannot find.
    root = Path(env["SCREENS_DIR"]) / DEVICE
    assert (root / "x11").is_dir() and (root / "run").is_dir()
    assert [c[1] for c in docker.calls if c[0] == "start"] == [
        f"couchdogs-screen-{DEVICE}", f"couchdogs-{DEVICE}-shell"]

    bodies = created(docker)
    screen = bodies[f"couchdogs-screen-{DEVICE}"]
    assert screen["Image"] == "couchdogs-screen:local"
    assert screen["Labels"]["couchdogs.screen"] == DEVICE
    hc = screen["HostConfig"]
    assert hc["Memory"] == hc["MemorySwap"] == GB
    assert hc["Init"] is True and hc["IpcMode"] == "host" and hc["CapAdd"] == ["SYS_NICE"]
    assert {"SCREEN_BACKEND=headless", "SCREEN_RESOLUTION=1280x720", "SCREEN_FPS=60",
            "XDG_RUNTIME_DIR=/run/couchdogs", "DISPLAY=:0"} <= set(screen["Env"])
    # No sound card and no DRM card: a device screen is headless, the render
    # node is all it needs.
    assert hc["Devices"] == [{"PathOnHost": "/dev/dri/renderD128",
                              "PathInContainer": "/dev/dri/renderD128",
                              "CgroupPermissions": "rwm"}]
    assert subpaths(screen) == {
        (spec.SCREENS_VOLUME, f"{DEVICE}/x11", "/tmp/.X11-unix"),
        (spec.SCREENS_VOLUME, f"{DEVICE}/run", "/run/couchdogs"),
    }

    shell = bodies[f"couchdogs-{DEVICE}-shell"]
    assert shell["Image"] == "couchdogs-shell:local"
    assert shell["Hostname"] == f"couchdogs-{DEVICE}-shell"
    assert shell["Entrypoint"] == ["bash", "/couchdogs/shell/screen-entry.sh"]
    assert f"RUNNER_URL=http://runner:8980/screens/{DEVICE}" in shell["Env"]
    hc = shell["HostConfig"]
    assert hc["Memory"] == 2 * GB
    # padd plugs a remote pad into the shell with fake-udev, which needs
    # NET_ADMIN and the pad's char major in the shell's own namespace.
    assert hc["CapAdd"] == ["NET_ADMIN"]
    assert hc["DeviceCgroupRules"] == ["c 13:* rmw"]
    assert hc["Tmpfs"] == {"/run/udev": "mode=755"}
    assert hc["Init"] is True
    assert subpaths(shell) >= {
        (spec.SCREENS_VOLUME, f"{DEVICE}/x11", "/tmp/.X11-unix"),
        (spec.SCREENS_VOLUME, f"{DEVICE}/run", "/run/couchdogs"),
        ("couchdogs-tools", None, "/opt/couchdogs-tools"),
    }
    assert shell["Labels"]["couchdogs.screen"] == DEVICE


def test_open_screen_reuses_running(env, screens, docker, padd, clock):
    # Review Focus 4: a restarted runner (or server) finds the screen in
    # Docker by its name and labels, not in memory.
    screens.open(DEVICE, 1280, 720, 60)
    docker.add(f"couchdogs-{DEVICE}-es-de", app_labels("es-de", 1000, screen=DEVICE))
    fresh = screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep)
    assert fresh.open(DEVICE, 1280, 720, 60)["screen"] == DEVICE
    assert len(docker.named("create")) == 2  # the screen and the shell, each once
    assert docker.containers[f"couchdogs-{DEVICE}-es-de"]["state"] == "running"
    assert ("front", DEVICE, f"couchdogs-{DEVICE}-shell", "short") in padd.calls

    # A screen that was idle-stopped is started again, never recreated.
    docker.stop(f"couchdogs-screen-{DEVICE}")
    docker.stop(f"couchdogs-{DEVICE}-shell")
    docker.calls.clear()
    assert fresh.open(DEVICE, 1280, 720, 60)["screen"] == DEVICE
    assert docker.named("create") == []
    assert [c[1] for c in docker.calls if c[0] == "start"] == [
        f"couchdogs-screen-{DEVICE}", f"couchdogs-{DEVICE}-shell"]


def test_release_stops_after_idle(screens, docker, clock):
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")
    screens.release(DEVICE)
    clock.now += 29 * 60
    screens.reconcile()
    assert docker.containers[f"couchdogs-{DEVICE}-es-de"]["state"] == "running"

    clock.now += 2 * 60
    screens.reconcile()
    app, shell, screen = (f"couchdogs-{DEVICE}-es-de", f"couchdogs-{DEVICE}-shell",
                          f"couchdogs-screen-{DEVICE}")
    ops = [c[:2] for c in docker.calls if c[0] in ("stop", "remove")]
    # Apps first (15 s to write their config), then the shell, then the screen.
    assert ops == [("stop", app), ("remove", app), ("stop", shell), ("stop", screen)]
    assert ("stop", app, 15) in docker.calls
    assert ("stop", shell, 15) in docker.calls and ("stop", screen, 15) in docker.calls
    # Stopped and kept, never removed: the next launch starts them again and
    # the volume's files (saves, the socket dir) stay.
    assert screen in docker.containers and shell in docker.containers
    assert docker.named("remove") == [("remove", app, {})]
    assert (Path(screens.root) / DEVICE / "run/pipewire-0").exists()


def test_relaunch_cancels_idle_stop(screens, docker, clock):
    screens.open(DEVICE, 1280, 720, 60)
    screens.release(DEVICE)
    clock.now += 10 * 60
    screens.open(DEVICE, 1280, 720, 60)  # a quick reconnect
    clock.now += 40 * 60
    screens.reconcile()
    assert docker.containers[f"couchdogs-screen-{DEVICE}"]["state"] == "running"
    assert docker.named("stop") == []


def test_release_of_an_unknown_screen_only_answers(screens, docker):
    assert screens.release(DEVICE) == {"screen": DEVICE}
    assert docker.named("stop") == []


def test_screen_not_ready_is_503(screens, docker):
    docker.exec_output = ""  # PipeWire up, Gamescope's node not yet
    with pytest.raises(screens_mod.ScreenNotReady):
        screens.open(DEVICE, 1280, 720, 60)
    # Left running: a later /screens reuses it instead of starting a new one.
    assert docker.containers[f"couchdogs-screen-{DEVICE}"]["state"] == "running"


def test_tv_is_not_a_device(screens):
    for device in ("tv", "d0123", "D0123456789AB", "../tv", "d0123456789ab\n"):
        with pytest.raises(screens_mod.ScreenError):
            screens.open(device, 1280, 720, 60)


def test_device_focus_uses_docker_exec(screens, docker):
    # The runner has no device screen's X11 socket mounted: focus runs the
    # X11 tools inside that screen's container.
    screens.open(DEVICE, 1280, 720, 60)
    screen = screens.runner(DEVICE).screen
    assert screen.set_baselayer(1000) is True
    name = f"couchdogs-screen-{DEVICE}"
    assert (name, ["xprop", "-root", "-f", "GAMESCOPECTRL_BASELAYER_APPID", "32co",
                   "-set", "GAMESCOPECTRL_BASELAYER_APPID", "1000"]) in docker.execs
    assert screen.windows() == []
    assert (name, ["xwininfo", "-root", "-children"]) in docker.execs
    assert screen.ready() is True


# --- the API paths -----------------------------------------------------------

def request(url, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


@pytest.fixture
def tv(env, docker, padd, clock):
    return runner_mod.Runner(env, docker, FakeScreen(), padd, clock=clock)


@pytest.fixture
def server(tv, screens):
    srv = api.make_api(tv, "127.0.0.1", 0, screens=screens)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_screen_paths_route_to_their_screen(server, screens, docker, env):
    assert request(server + "/screens", "POST",
                   {"device": DEVICE, "width": 1280, "height": 720, "fps": 60}) == (
        200, {"screen": DEVICE, "pipewire": f"{SOCKET}/{DEVICE}/run/pipewire-0"})
    assert request(server + f"/screens/{DEVICE}/home")[0] == 200

    assert request(server + f"/screens/{DEVICE}/launch", "POST",
                   {"app_id": "es-de"}) == (200, {"started": "es-de"})
    body = created(docker)[f"couchdogs-{DEVICE}-es-de"]
    assert subpaths(body) >= {
        (spec.SCREENS_VOLUME, f"{DEVICE}/x11", "/tmp/.X11-unix"),
        (spec.SCREENS_VOLUME, f"{DEVICE}/run", "/run/couchdogs"),
        ("couchdogs-tools", None, "/opt/couchdogs-tools"),
    }
    assert body["Labels"]["couchdogs.screen"] == DEVICE
    # The app's windows go to the device screen's Gamescope, not the TV's.
    assert any(e[0] == f"couchdogs-screen-{DEVICE}" and "GAMESCOPECTRL_BASELAYER_APPID" in e[1]
               for e in docker.execs)
    assert request(server + f"/screens/{DEVICE}/home", "POST", {})[0] == 200
    assert ("front", DEVICE, f"couchdogs-{DEVICE}-shell", "short") in screens.padd.calls
    assert request(server + f"/screens/{DEVICE}/stop", "POST", {"app_id": "es-de"})[0] == 200

    # The bare paths still mean the TV.
    assert request(server + "/launch", "POST", {"app_id": "plex"}) == (200, {"started": "plex"})
    assert f"couchdogs-tv-plex" in docker.containers
    assert request(server + f"/screens/{DEVICE}/home")[1]["apps"]


def test_bad_device_is_400(server):
    body = {"device": "tv", "width": 1280, "height": 720, "fps": 60}
    assert request(server + "/screens", "POST", body)[0] == 400
    assert request(server + "/screens/tv/home")[0] == 400


def test_not_ready_screen_is_503_over_http(server, docker):
    docker.exec_output = ""
    status, body = request(server + "/screens", "POST",
                           {"device": DEVICE, "width": 1280, "height": 720, "fps": 60})
    assert status == 503 and "not" in body["error"]
