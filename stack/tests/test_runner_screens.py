"""A screen of its own per remote device (M6a Task 10): stack/runner/screens.py.

The fake Docker here answers the way the real one does for this code:
starting a screen container makes its PipeWire socket appear (the entry
script binds it), and `docker exec couchdogs-screen-D` is where focus
happens, because the runner has no X11 socket of a device screen mounted.
"""
import json
import shutil
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from conftest import add_recipe, write_store

import api
import runner as runner_mod
import screens as screens_mod
import spec
import viewer
from test_runner import RECIPES, FakeDocker as BaseDocker, FakePadd, FakeScreen, app_labels

DEVICE = "d0123456789ab"
GB = 1024**3
SOCKET = "/run/couchdogs-screens"
# The TV screen's run directory as the runner sees it (compose mounts tv-run
# there, ADR 0033); a test points it at a temporary folder.
TV_RUN = "/run/couchdogs-tv"


TV_SCREEN = "couchdogs-screen-tv-1"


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
        self.networks = {}  # container name -> NetworkSettings.Networks
        self.no_picture = set()  # containers whose PipeWire has no Gamescope node
        self.images.add("couchdogs-viewer:local")

    def inspect(self, name):
        info = super().inspect(name)
        if info is not None and name in self.networks:
            info["NetworkSettings"] = {"Networks": self.networks[name]}
        return info

    def exec(self, name, cmd, user="root", timeout=30):
        self.execs.append((name, list(cmd)))
        if name == TV_SCREEN and cmd[:2] == ["pw-cli", "ls"]:
            # The real TV container has no XDG_RUNTIME_DIR: bare pw-cli fails.
            return 1, 'Error: "failed to connect: Host is down"\n'
        if cmd[:1] == ["env"]:
            cmd = [c for c in cmd[1:] if "=" not in c]
        if cmd[:2] == ["pw-cli", "ls"]:
            return 0, "" if name in self.no_picture else self.exec_output
        return 0, ""

    def start(self, name):
        super().start(name)
        if name.startswith("couchdogs-screen-"):
            sock = self.root / name.removeprefix("couchdogs-screen-") / "run/pipewire-0"
            sock.parent.mkdir(parents=True, exist_ok=True)
            sock.write_text("")


@pytest.fixture
def env(tmp_path: Path):
    # A short root: a screen's pill socket is a Unix socket, and a real path is
    # limited to about 100 characters, which pytest's tmp_path alone is not.
    root = Path(tempfile.mkdtemp(prefix="cd-"))
    env = {
        "DATA_DIR": "/data",
        "COUCHDOGS_MEM_BUDGET": "8g",
        "RENDER_NODE": "/dev/dri/renderD128",
        "SHELL_MEM_LIMIT": "2g",
        "SCREEN_IDLE_MINUTES": "30",
        "SCREENS_DIR": str(root / "screens"),
        "TV_RUN_DIR": str(root / "tv-run"),
        "STATE_DIR": str(root / "state"),
        # The compose network a device shell's page reaches the runner on.
        # In compose it is found on the runner's own container (see below).
        "COUCHDOGS_NETWORK": "couchdogs_default",
        "IMAGE_PREFIX": "",
        "IMAGE_TAG": "local",
    }
    write_store(env, RECIPES)
    yield env
    shutil.rmtree(root, ignore_errors=True)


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
def tv(env, docker, padd, clock):
    return runner_mod.Runner(env, docker, FakeScreen(), padd, clock=clock)


@pytest.fixture
def screens(env, docker, padd, clock, tv):
    # Stops run inline here, so a test can assert the result of a reconcile;
    # production runs each idle stop on its own thread (screens.reconcile).
    return screens_mod.Screens(env, docker, padd, clock=clock, mono=clock, sleep=clock.sleep,
                               spawn=lambda fn: fn(), budget_lock=tv._budget_lock, tv=tv)


def created(docker):
    return {c[1]: c[2] for c in docker.named("create")}


def subpaths(body):
    return {(m["Source"], (m.get("VolumeOptions") or {}).get("Subpath"), m["Target"])
            for m in body["HostConfig"]["Mounts"]}



def test_a_reconnect_replaces_a_shell_on_an_old_image(screens, docker):
    # Device shells live across reconnects, so a new shell image reached only
    # the TV (the handheld kept the old home, 2026-11-16). A reconnect now
    # swaps the shell; the screen and its apps stay.
    screens.open(DEVICE, 1280, 720, 60)
    docker.images.add("couchdogs-shell:local")
    docker.image_ids["couchdogs-shell:local"] = "sha256:new"
    docker.calls.clear()
    screens.open(DEVICE, 1280, 720, 60)
    shell = f"couchdogs-{DEVICE}-shell"
    assert ("stop", shell, 15) in docker.calls
    assert [c[1] for c in docker.named("create")] == [shell]
    assert docker.containers[shell]["image"] == "sha256:new"
    assert ("stop", f"couchdogs-screen-{DEVICE}", 15) not in docker.calls


def test_a_running_screen_on_an_old_image_keeps_an_app_s_display(screens, docker, capsys):
    # A screen somebody plays on is left alone: making it again would take the
    # app's display away. Today's behaviour, with one line saying why.
    screens.open(DEVICE, 1280, 720, 60)
    docker.add(f"couchdogs-es-de-{DEVICE}", app_labels("es-de", 1000, screen=DEVICE))
    docker.images.add("couchdogs-screen:local")
    docker.image_ids["couchdogs-screen:local"] = "sha256:new"
    docker.calls.clear()
    screens.open(DEVICE, 1280, 720, 60)
    assert docker.named("create") == [] and docker.named("stop") == []
    assert capsys.readouterr().err.count("but an app runs on it: kept") == 1


def test_a_free_running_screen_on_an_old_image_is_made_again(screens, docker, capsys):
    # Owner, 2026-11-21: a device that reconnected before the idle stop kept its
    # screen on an old image for hours, so the hold pill still drew with the old
    # styling. Nothing runs on it here, so only its home is lost, and the device
    # is opening it now.
    screens.open(DEVICE, 1280, 720, 60)
    screen = f"couchdogs-screen-{DEVICE}"
    shell = f"couchdogs-{DEVICE}-shell"
    docker.images.add("couchdogs-screen:local")
    docker.image_ids["couchdogs-screen:local"] = "sha256:new"
    screens.release(DEVICE)  # the device left; it reconnects before the idle stop
    docker.calls.clear()
    screens.open(DEVICE, 1280, 720, 60)
    # The shell goes first, then the screen: nothing on it loses its display.
    assert [c[1] for c in docker.named("stop")] == [shell, screen]
    assert [c[1] for c in docker.named("create")] == [screen, shell]
    assert docker.containers[screen]["image"] == "sha256:new"
    assert docker.containers[shell]["state"] == "running"
    assert capsys.readouterr().err.count("making it and its shell again") == 1


def test_a_keepalive_never_remakes_a_screen_under_its_stream(screens, docker):
    # The server's five-minute keepalive posts /screens while the device still
    # streams its home: an old image waits for the device to leave, or the
    # stream would go black under it.
    screens.open(DEVICE, 1280, 720, 60)
    docker.images.add("couchdogs-screen:local")
    docker.image_ids["couchdogs-screen:local"] = "sha256:new"
    docker.calls.clear()
    screens.open(DEVICE, 1280, 720, 60)
    assert docker.named("create") == [] and docker.named("stop") == []


def test_a_stopped_screen_on_an_old_image_is_made_again(screens, docker):
    screens.open(DEVICE, 1280, 720, 60)
    name = f"couchdogs-screen-{DEVICE}"
    docker.containers[name]["state"] = "exited"
    docker.images.add("couchdogs-screen:local")
    docker.image_ids["couchdogs-screen:local"] = "sha256:new"
    docker.calls.clear()
    screens.open(DEVICE, 1280, 720, 60)
    assert [c[1] for c in docker.named("create")] == [name]
    assert docker.containers[name]["image"] == "sha256:new"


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
    # The render node and the GPU's primary node: headless Gamescope makes its
    # Vulkan device from the primary one and aborts without it, even though it
    # never modesets and never takes DRM master (H1).
    assert hc["Devices"] == [
        {"PathOnHost": "/dev/dri/renderD128", "PathInContainer": "/dev/dri/renderD128",
         "CgroupPermissions": "rwm"},
        {"PathOnHost": "/dev/dri/card0", "PathInContainer": "/dev/dri/card0",
         "CgroupPermissions": "rwm"},
    ]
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
        # Any home pairs and forgets devices: a household may have no TV.
        ("couchdogs-pair", None, "/run/couchdogs-pair"),
    }
    assert ("couchdogs-pair", None, "/run/couchdogs-pair") not in subpaths(screen)
    assert shell["Labels"]["couchdogs.screen"] == DEVICE


def test_screen_and_shell_bodies_have_no_stack_binds(env, docker, padd, clock):
    # entry.sh and the shell's code live in the images, not in COUCHDOGS_DIR.
    assert "COUCHDOGS_DIR" not in env
    s = screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep, spawn=lambda fn: fn())
    for body in (s._screen_spec(DEVICE, 1280, 720, 60)[1], s._shell_spec(DEVICE)[1]):
        binds = body["HostConfig"].get("Binds", [])
        assert not any("entry.sh" in b or "/couchdogs/shell" in b or "cont-init" in b
                       or "couchdogs-screen" in b for b in binds), binds
    assert body["Entrypoint"] == ["bash", "/couchdogs/shell/screen-entry.sh"]


def test_device_screen_card_node_follows_the_env(env, docker, padd, clock):
    # A second GPU, or a card that is not card0: CARD_NODE says which, and
    # DRI_CARD (compose's own card node for the TV) is the fallback so an
    # install that already works needs no new setting.
    env["CARD_NODE"] = "/dev/dri/card1"
    s = screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep,
                            spawn=lambda fn: fn())
    s.open(DEVICE, 1280, 720, 60)
    devices = {d["PathOnHost"] for d in created(docker)[f"couchdogs-screen-{DEVICE}"]["HostConfig"]["Devices"]}
    assert devices == {"/dev/dri/renderD128", "/dev/dri/card1"}

    del env["CARD_NODE"]
    env["DRI_CARD"] = "/dev/dri/card2"
    fresh = screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep,
                                spawn=lambda fn: fn())
    assert fresh._card_node() == "/dev/dri/card2"
    del env["DRI_CARD"]
    assert fresh._card_node() == "/dev/dri/card0"


def test_a_dead_screen_answers_503_at_once(env, screens, docker, clock):
    # Gamescope aborts at start (a missing GPU node did exactly that on the
    # host) and the container exits. Polling `docker exec` into a stopped
    # container for READY_TIMEOUT cannot succeed, so /screens gives up on the
    # first pass instead of leaving the client waiting 30 s (H1).
    docker.exec_output = ""
    real_exec = docker.exec

    def exec_and_die(name, cmd, user="root", timeout=30):
        answer = real_exec(name, cmd, user=user, timeout=timeout)
        docker.stop(f"couchdogs-screen-{DEVICE}")
        docker.containers[f"couchdogs-screen-{DEVICE}"]["exit_code"] = 1
        return answer

    docker.exec = exec_and_die
    with pytest.raises(screens_mod.ScreenNotReady):
        screens.open(DEVICE, 1280, 720, 60)
    polls = [e for e in docker.execs if e[1][:2] == ["pw-cli", "ls"]]
    assert len(polls) == 1


def test_startup_removes_exited_leftover_screens_but_not_running_ones(env, docker, padd, clock):
    device = DEVICE
    other = "d00000000beef"
    screen, shell = f"couchdogs-screen-{device}", f"couchdogs-{device}-shell"
    old_screen, old_shell = f"couchdogs-screen-{other}", f"couchdogs-{other}-shell"
    docker.add(screen, {"couchdogs.screen": device, "couchdogs.role": "screen"})
    docker.add(shell, {"couchdogs.screen": device, "couchdogs.role": "shell"})
    docker.add(old_screen, {"couchdogs.screen": other, "couchdogs.role": "screen"}, state="exited")
    docker.add(old_shell, {"couchdogs.screen": other, "couchdogs.role": "shell"}, state="exited")
    docker.add("couchdogs-screen-tv-1", {}, state="exited")
    docker.add(f"couchdogs-{device}-es-de", app_labels("es-de", 1000), state="exited")
    screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep, spawn=lambda fn: fn())
    assert screen in docker.containers and shell in docker.containers
    assert old_screen not in docker.containers and old_shell not in docker.containers
    assert "couchdogs-screen-tv-1" in docker.containers
    assert f"couchdogs-{device}-es-de" in docker.containers


def test_a_failed_start_removes_the_created_container(screens, docker):
    # create() then start() fails (a missing device or a daemon error): the
    # half-made container must not be left behind as an exited orphan.
    real_start = docker.start

    def failing(name):
        if name == f"couchdogs-screen-{DEVICE}":
            raise runner_mod.DockerError(500, "cannot start")
        return real_start(name)
    docker.start = failing
    with pytest.raises(runner_mod.DockerError, match="cannot start"):
        screens.open(DEVICE, 1280, 720, 60)
    assert f"couchdogs-screen-{DEVICE}" not in docker.containers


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

    # A screen that was idle-stopped (removed) is made again on the next open.
    del docker.containers[f"couchdogs-screen-{DEVICE}"]
    del docker.containers[f"couchdogs-{DEVICE}-shell"]
    docker.calls.clear()
    assert fresh.open(DEVICE, 1280, 720, 60)["screen"] == DEVICE
    assert [c[1] for c in docker.named("create")] == [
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
    assert ops == [("stop", app), ("remove", app), ("stop", shell), ("remove", shell),
                   ("stop", screen), ("remove", screen)]
    assert ("stop", app, 15) in docker.calls
    assert ("stop", shell, 15) in docker.calls and ("stop", screen, 15) in docker.calls
    # Removed after stopping, without volumes: the volume's files stay.
    assert screen not in docker.containers and shell not in docker.containers
    assert app not in docker.containers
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
    assert ("couchdogs-pair", None, "/run/couchdogs-pair") not in subpaths(body)  # apps never pair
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


# --- Fix round 1 -------------------------------------------------------------

def test_shell_uses_the_runners_compose_network(screens, docker, env):
    # The shell's page calls RUNNER_URL=http://runner:8980, a compose service
    # name: it resolves only on the compose network, not on Docker's default
    # bridge. The screen itself never calls the runner.
    screens.open(DEVICE, 1280, 720, 60)
    shell = created(docker)[f"couchdogs-{DEVICE}-shell"]
    assert shell["HostConfig"]["NetworkMode"] == env["COUCHDOGS_NETWORK"]
    screen = created(docker)[f"couchdogs-screen-{DEVICE}"]
    assert screen["HostConfig"]["NetworkMode"] == "bridge"


def test_network_found_on_the_runners_own_container(env, docker, padd, clock, monkeypatch):
    # No COUCHDOGS_NETWORK: the runner asks Docker which network its own
    # container is on (Docker sets the hostname to the container id), so no
    # host-specific network name is written down.
    del env["COUCHDOGS_NETWORK"]
    monkeypatch.setattr(screens_mod.socket, "gethostname", lambda: "abc123abc123")
    docker.add("abc123abc123", {})
    docker.networks["abc123abc123"] = {
        "other_net": {"Aliases": ["abc123abc123"]},
        "couchdogs_default": {"Aliases": ["runner", "abc123abc123"]},
    }
    s = screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep,
                            spawn=lambda fn: fn())
    assert s.network() == "couchdogs_default"


def test_idle_armed_for_screens_found_at_start(env, screens, docker, clock):
    # The idle timer lives in memory, so a runner restart must re-arm it for
    # every running device screen (the server does not release on a crash).
    screens.open(DEVICE, 1280, 720, 60)
    fresh = screens_mod.Screens(env, docker, screens.padd, clock=clock, sleep=clock.sleep,
                                spawn=lambda fn: fn())
    fresh.reconcile()
    clock.now += 31 * 60
    fresh.reconcile()
    assert f"couchdogs-screen-{DEVICE}" not in docker.containers


def test_open_clears_the_idle_deadline_of_a_running_screen(env, screens, docker, clock):
    # Important I1: a runner restart finds a device screen that a player is
    # streaming from and arms its idle timer. The device never calls /screens
    # again while it streams, so the server's keepalive is what keeps the
    # screen: /screens on a screen that is already running clears the deadline.
    screens.open(DEVICE, 1280, 720, 60)
    fresh = screens_mod.Screens(env, docker, screens.padd, clock=clock, sleep=clock.sleep,
                                spawn=lambda fn: fn())
    fresh.reconcile()  # found running: the idle timer starts
    clock.now += 25 * 60
    fresh.open(DEVICE, 1280, 720, 60)  # the server's keepalive, mid-stream
    clock.now += 10 * 60  # past the deadline the restart armed (35 min in)
    fresh.reconcile()
    assert docker.containers[f"couchdogs-screen-{DEVICE}"]["state"] == "running"
    assert docker.named("stop") == []


def test_idle_armed_after_503(screens, docker, clock):    # The screen is left running when it never became ready; if the client
    # gives up, nobody releases it, so the timer must be armed already.
    docker.exec_output = ""
    with pytest.raises(screens_mod.ScreenNotReady):
        screens.open(DEVICE, 1280, 720, 60)
    docker.exec_output = 'node.name = "gamescope"\n'
    clock.now += 31 * 60
    screens.reconcile()
    assert f"couchdogs-screen-{DEVICE}" not in docker.containers


def test_open_during_idle_stop_ends_with_a_running_screen(screens, docker, clock):
    # The stop takes up to 15 s per container: a reconnect in that window
    # must wait for it and then start the screen again, not get a screen
    # that is stopped underneath it.
    screens.open(DEVICE, 1280, 720, 60)
    screens.release(DEVICE)
    clock.now += 31 * 60
    entered, gate = threading.Event(), threading.Event()
    real_stop = docker.stop

    def slow_stop(name, timeout=15):
        if name == f"couchdogs-{DEVICE}-shell":
            entered.set()
            gate.wait(5)
        return real_stop(name, timeout)
    docker.stop = slow_stop
    stopper = threading.Thread(target=screens.reconcile)
    stopper.start()
    assert entered.wait(5)
    result = {}
    opener = threading.Thread(target=lambda: result.setdefault(
        "screen", screens.open(DEVICE, 1280, 720, 60)))
    opener.start()
    opener.join(0.3)
    assert opener.is_alive()  # waiting on the stop, not answering 200 yet
    gate.set()
    stopper.join(5)
    opener.join(5)
    assert result["screen"]["screen"] == DEVICE
    assert docker.containers[f"couchdogs-screen-{DEVICE}"]["state"] == "running"
    assert docker.containers[f"couchdogs-{DEVICE}-shell"]["state"] == "running"


def test_tv_reconcile_does_not_wait_for_a_device_stop(tv, screens, docker, clock):
    # An idle stop waits 15 s per container. On the TV's tick that would be
    # 45 s without Home/resending the front; device screens get their own loop.
    screens.open(DEVICE, 1280, 720, 60)
    screens.release(DEVICE)
    clock.now += 31 * 60
    entered, gate = threading.Event(), threading.Event()
    real_stop = docker.stop

    def slow_stop(name, timeout=15):
        if name == f"couchdogs-screen-{DEVICE}":
            entered.set()
            gate.wait(5)
        return real_stop(name, timeout)
    docker.stop = slow_stop
    stop = threading.Event()
    loop = threading.Thread(target=api.screens_forever, args=(screens, stop, 0.01), daemon=True)
    loop.start()
    try:
        assert entered.wait(5)
        started = time.monotonic()
        tv.reconcile()
        assert time.monotonic() - started < 1
    finally:
        gate.set()
        stop.set()
        loop.join(5)


def test_launches_over_budget_on_two_screens_start_one(env, screens, docker, padd, clock):
    # The budget is the host's safety net and covers every screen: a TV launch
    # and a device launch must not both pass it.
    tv = runner_mod.Runner(env, docker, FakeScreen(), padd, clock=clock,
                           budget_lock=screens.budget_lock)
    screens.open(DEVICE, 1280, 720, 60)
    entered, gate = threading.Event(), threading.Event()
    real_create = docker.create

    def slow_create(name, body):
        if name == f"couchdogs-{DEVICE}-es-de":
            entered.set()
            gate.wait(5)
        return real_create(name, body)
    docker.create = slow_create
    started = {}
    device = threading.Thread(target=lambda: started.setdefault(
        "device", screens.runner(DEVICE).launch("es-de")))
    device.start()
    assert entered.wait(5)  # the device launch holds the budget while it creates
    try:
        # 6 GB of es-de is committed: Plex (4 GB) no longer fits the 8 GB budget.
        assert tv.launch("plex") == {"needs_stop": ["es-de"],
                                     "stop_on": {"es-de": f"Device {DEVICE[-4:]}"}}
    finally:
        gate.set()
        device.join(5)
    assert started["device"] == {"started": "es-de"}
    assert "couchdogs-tv-plex" not in docker.containers


# --- joining the TV (M6c step 1) ---------------------------------------------

TV_PIPEWIRE = "/run/couchdogs-tv/pipewire-0"


def joins_sent(padd):
    return [c[1] for c in padd.calls if c[0] == "joins"]


def test_a_device_joins_the_tv(screens, padd):
    screens.open(DEVICE, 1280, 720, 60)
    assert screens.source(DEVICE) == {"screen": DEVICE, "pipewire": f"{SOCKET}/{DEVICE}/run/pipewire-0",
                                      "front": None}
    state = screens.join(DEVICE, "tv")
    assert state["joined"] == "tv"
    assert screens.source(DEVICE) == {"screen": "tv", "pipewire": TV_PIPEWIRE, "front": None}
    # padd hears the whole map, so a padd restart converges on the next send.
    assert joins_sent(padd)[-1] == {DEVICE: "tv"}


def test_source_says_whether_an_app_is_in_front(screens, docker):
    # ADR 0048: the server shows the touch menu's badge only while an app is in
    # front of the device's own screen; its home needs none.
    screens.open(DEVICE, 1280, 720, 60)
    assert screens.source(DEVICE)["front"] is None
    screens.runner(DEVICE).launch("es-de")
    assert screens.source(DEVICE) == {"screen": DEVICE,
                                      "pipewire": f"{SOCKET}/{DEVICE}/run/pipewire-0",
                                      "front": "es-de"}
    screens.runner(DEVICE).stop("es-de")
    assert screens.source(DEVICE)["front"] is None


def test_a_device_home_offers_the_tv_and_the_tv_home_does_not(screens, tv):
    screens.open(DEVICE, 1280, 720, 60)
    home = screens.home(DEVICE)
    assert home["join"] == [{"screen": "tv", "title": "The TV",
                             "front_title": None, "away_minutes": None}]
    assert home["joined"] is None
    assert "apps" in home
    assert "join" not in tv.state() and "joined" not in tv.state()


def test_a_join_needs_a_screen_that_is_there_and_is_not_your_own(screens):
    screens.open(DEVICE, 1280, 720, 60)
    with pytest.raises(screens_mod.ScreenError, match="unknown screen"):
        screens.join(DEVICE, "kitchen")
    with pytest.raises(screens_mod.ScreenError, match="own screen"):
        screens.join(DEVICE, DEVICE)
    # A device id with no screen running is not something to join.
    with pytest.raises(screens_mod.ScreenError, match="no open screen"):
        screens.join(DEVICE, OTHER)


def test_join_and_source_of_a_screen_never_opened(screens):
    with pytest.raises(screens_mod.NoSuchScreen):
        screens.join(DEVICE, "tv")
    with pytest.raises(screens_mod.NoSuchScreen):
        screens.source(DEVICE)


def test_home_on_the_device_leaves_the_tv(screens, padd):
    screens.open(DEVICE, 1280, 720, 60)
    screens.join(DEVICE, "tv")
    # Guide on a joined pad: padd asks for the device's home (spec section 4).
    state = screens.go_home(DEVICE)
    assert state["joined"] is None
    assert screens.source(DEVICE)["screen"] == DEVICE
    assert joins_sent(padd)[-1] == {}
    assert ("front", DEVICE, f"couchdogs-{DEVICE}-shell", "short") in padd.calls


def test_release_leaves_the_tv(screens, padd):
    screens.open(DEVICE, 1280, 720, 60)
    screens.join(DEVICE, "tv")
    screens.release(DEVICE)
    # A reconnect lands on the device's own home, not inside the TV.
    assert screens.source(DEVICE)["screen"] == DEVICE
    assert joins_sent(padd)[-1] == {}


def test_release_of_the_device_the_tv_shows_brings_the_tv_home(screens, tv, docker, padd, pills):
    # Nobody drives a released screen: a TV left on it shows a still picture.
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.tv_join(DEVICE)
    screens.release(DEVICE)
    assert tv.watching() is None and tv.front() is None
    assert joins_sent(padd)[-1] == {}
    assert ("tv", "Handheld left", 4) in toasts(pills)


def test_release_with_an_app_open_keeps_the_tv_on_it(screens, tv):
    # The TV plays on what the handheld started (ADR 0019).
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")
    screens.tv_join(DEVICE)
    screens.release(DEVICE)
    assert tv.watching() == DEVICE


def test_release_of_another_device_keeps_the_tv_view(screens, tv):
    screens.open(DEVICE, 1280, 720, 60)
    screens.open(OTHER, 1280, 720, 60)
    screens.tv_join(DEVICE)
    screens.release(OTHER)
    assert tv.watching() == DEVICE


def test_reconcile_resends_the_joins(screens, padd):
    screens.open(DEVICE, 1280, 720, 60)
    screens.join(DEVICE, "tv")
    padd.calls.clear()
    screens.reconcile()
    assert joins_sent(padd) == [{DEVICE: "tv"}]


def test_join_over_http(server, screens):
    assert request(server + f"/screens/{DEVICE}/join", "POST", {"screen": "tv"})[0] == 404
    request(server + "/screens", "POST", {"device": DEVICE, "width": 1280, "height": 720, "fps": 60})
    assert request(server + f"/screens/{DEVICE}/source") == (
        200, {"screen": DEVICE, "pipewire": f"{SOCKET}/{DEVICE}/run/pipewire-0", "front": None})
    code, state = request(server + f"/screens/{DEVICE}/join", "POST", {"screen": "tv"})
    assert code == 200 and state["joined"] == "tv"
    assert request(server + f"/screens/{DEVICE}/source") == (
        200, {"screen": "tv", "pipewire": TV_PIPEWIRE, "front": None})
    assert request(server + f"/screens/{DEVICE}/home")[1]["joined"] == "tv"
    assert request(server + f"/screens/{DEVICE}/join", "POST", {"screen": "kitchen"}) == (
        400, {"error": "unknown screen: 'kitchen'"})
    assert request(server + f"/screens/{DEVICE}/join", "POST", {})[0] == 400
    assert request(server + f"/screens/{DEVICE}/home", "POST", {})[1]["joined"] is None
    assert request(server + "/screens/d000000000001/source")[0] == 404


# --- any screen joins any other (ADR 0025) ----------------------------------

THIRD = "d000000000a11"


def test_a_device_joins_another_device(screens, docker, padd, pills):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    state = screens.join(DEVICE, OTHER)
    assert state["joined"] == OTHER
    # The server swaps the stream to that screen's own PipeWire socket.
    assert screens.source(DEVICE) == {"screen": OTHER,
                                      "pipewire": f"{SOCKET}/{OTHER}/run/pipewire-0",
                                      "front": None}
    assert joins_sent(padd)[-1] == {DEVICE: OTHER}
    # The players on that screen are told who came in.
    assert toasts(pills) == [(OTHER, "Handheld joined", 4)]


def test_two_devices_may_join_each_other(screens, padd):
    # A device screen only ever shows its own apps, so D -> E while E -> D is
    # no loop: each sees the other's screen (ADR 0025).
    screens.open(DEVICE, 1280, 720, 60)
    screens.open(OTHER, 1280, 720, 60)
    screens.join(DEVICE, OTHER)
    screens.join(OTHER, DEVICE)
    assert screens.source(DEVICE)["screen"] == OTHER
    assert screens.source(OTHER)["screen"] == DEVICE
    assert joins_sent(padd)[-1] == {DEVICE: OTHER, OTHER: DEVICE}


def test_a_join_to_a_device_with_no_picture_is_409(screens, docker):
    screens.open(DEVICE, 1280, 720, 60)
    screens.open(OTHER, 1280, 720, 60)
    docker.no_picture.add(f"couchdogs-screen-{OTHER}")
    assert [j["screen"] for j in screens.home(DEVICE)["join"]] == ["tv"]
    with pytest.raises(screens_mod.ScreenUnavailable, match="no picture"):
        screens.join(DEVICE, OTHER)
    assert screens.source(DEVICE)["screen"] == DEVICE


def test_a_device_join_over_http(screens, server):
    for device in (DEVICE, OTHER):
        assert request(server + "/screens", "POST", {"device": device, "width": 1280,
                                                      "height": 720, "fps": 60})[0] == 200
    code, home = request(server + f"/screens/{DEVICE}/join", "POST", {"screen": OTHER})
    assert code == 200 and home["joined"] == OTHER
    assert request(server + f"/screens/{DEVICE}/source") == (
        200, {"screen": OTHER, "pipewire": f"{SOCKET}/{OTHER}/run/pipewire-0", "front": None})
    assert request(server + f"/screens/{DEVICE}/join", "POST", {"screen": DEVICE}) == (
        400, {"error": "a device cannot join its own screen"})


def test_a_join_ends_when_the_screen_joined_stops(screens, docker, padd, capsys):
    screens.open(DEVICE, 1280, 720, 60)
    screens.open(OTHER, 1280, 720, 60)
    screens.join(DEVICE, OTHER)
    padd.calls.clear()
    # The screen stops (idle, or Gamescope ended): the device is back home and
    # its pads must follow it there.
    docker.containers[f"couchdogs-screen-{OTHER}"]["state"] = "exited"
    screens.reconcile()
    assert joins_sent(padd)[-1] == {}
    assert screens.source(DEVICE)["screen"] == DEVICE
    assert f"{DEVICE}: {OTHER}'s screen stopped, back home" in capsys.readouterr().err


# --- leaving an app behind on the screen joined (ADR 0033 amendment) --------

def leaver_toasts(pills, home):
    return [text for screen, text, _ in toasts(pills) if screen == home]


def test_a_leave_from_a_joined_app_toasts_what_is_still_running(screens, pills):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    screens.runner(OTHER).launch("es-de")
    screens.join(DEVICE, OTHER)
    home = screens.go_home(DEVICE)
    assert leaver_toasts(pills, DEVICE) == ["EmulationStation is still running on Phone"]
    # No card any more: the home carries no note to answer.
    assert "left" not in home


def test_a_leave_from_a_screen_showing_its_shell_says_left(screens, pills):
    screens.open(DEVICE, 1280, 720, 60)
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    screens.join(DEVICE, OTHER)
    screens.go_home(DEVICE)
    assert leaver_toasts(pills, DEVICE) == ["Left Phone"]


def test_a_leave_from_the_tv_names_the_tvs_app(screens, tv, pills):
    screens.open(DEVICE, 1280, 720, 60)
    tv.launch("es-de")
    screens.join(DEVICE, "tv")
    screens.go_home(DEVICE)
    assert leaver_toasts(pills, DEVICE) == ["EmulationStation is still running on the TV"]


def test_a_leave_does_not_name_the_tvs_viewer(screens, tv, pills):
    # The TV shows another device's picture: not an app of the TV's.
    screens.open(DEVICE, 1280, 720, 60)
    screens.open(OTHER, 1280, 720, 60)
    screens.tv_join(OTHER)
    screens.join(DEVICE, "tv")
    pills.clear()
    screens.go_home(DEVICE)
    assert leaver_toasts(pills, DEVICE) == ["Left the TV"]


def test_the_tvs_home_toasts_the_app_it_left_on_a_device(screens, tv, pills):
    # Every home is equal (ADR 0033 amendment): the TV's own Home says the same.
    screens.open(DEVICE, 1280, 720, 60, name="Laptop")
    screens.runner(DEVICE).launch("es-de")
    screens.tv_join(DEVICE)
    home = screens.tv_go_home()
    assert leaver_toasts(pills, "tv") == ["EmulationStation is still running on Laptop"]
    assert "left" not in home


def test_the_left_paths_are_gone(server, screens):
    assert request(server + "/screens", "POST", {"device": DEVICE, "width": 1280,
                                                  "height": 720, "fps": 60})[0] == 200
    assert request(server + f"/screens/{DEVICE}/left", "POST", {})[0] == 404
    assert request(server + "/left", "POST", {})[0] == 404


def test_a_released_device_says_how_long_its_owner_has_been_away(screens, clock):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    assert screens.home(DEVICE)["join"][1]["away_minutes"] is None  # it is here
    screens.release(OTHER)  # it keeps running, with the game in it
    assert screens.home(DEVICE)["join"][1]["away_minutes"] == 0
    clock.now += 5 * 60 + 40
    assert screens.home(DEVICE)["join"][1]["away_minutes"] == 5


def test_a_device_home_lists_the_tv_first_then_the_devices_by_title(screens):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    screens.open(THIRD, 1280, 720, 60, name="Alarm clock")
    home = screens.home(DEVICE)
    assert [j["title"] for j in home["join"]] == ["The TV", "Alarm clock", "Phone"]
    # Never its own screen, and one shape on every home.
    assert [j["screen"] for j in screens.home(OTHER)["join"]] == ["tv", THIRD, DEVICE]
    assert set(home["join"][0]) == {"screen", "title", "front_title", "away_minutes"}


def test_a_test_screen_is_never_offered_and_cannot_be_joined(screens, docker):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Test rig", test=True)
    screen = f"couchdogs-screen-{OTHER}"
    assert docker.containers[screen]["labels"]["couchdogs.test"] == "1"
    assert "couchdogs.test" not in docker.containers[f"couchdogs-screen-{DEVICE}"]["labels"]
    # A reused screen keeps what it was opened as, like its name.
    screens.open(OTHER, 1280, 720, 60)
    assert docker.containers[screen]["labels"]["couchdogs.test"] == "1"
    assert [j["screen"] for j in screens.home(DEVICE)["join"]] == ["tv"]
    assert [j["screen"] for j in screens.tv_home()["join"]] == [DEVICE]
    with pytest.raises(screens_mod.ScreenError, match="test screen"):
        screens.join(DEVICE, OTHER)
    assert screens._join_ok(DEVICE, OTHER) is False


@pytest.mark.parametrize("value,tested", [(True, True), ("yes", False), (1, False), (None, False)])
def test_only_a_true_test_key_opens_a_test_screen(server, docker, value, tested):
    body = {"device": DEVICE, "width": 1280, "height": 720, "fps": 60, "test": value}
    assert request(server + "/screens", "POST", body)[0] == 200
    labels = docker.containers[f"couchdogs-screen-{DEVICE}"]["labels"]
    assert ("couchdogs.test" in labels) is tested



def test_a_tv_without_a_picture_is_not_offered(screens, docker, clock):
    screens.open(DEVICE, 1280, 720, 60)
    docker.no_picture.add(TV_SCREEN)
    # Joining a TV that shows nothing would move the pad there and leave the
    # device's stream on its own screen: a dead pad (final review I1).
    assert screens.home(DEVICE)["join"] == []
    with pytest.raises(screens_mod.ScreenUnavailable, match="the TV is not on"):
        screens.join(DEVICE, "tv")
    assert screens.source(DEVICE)["screen"] == DEVICE
    docker.no_picture.clear()
    clock.now += 5  # past the cached answer
    assert screens.home(DEVICE)["join"] == [{"screen": "tv", "title": "The TV",
                                            "front_title": None, "away_minutes": None}]
    assert screens.join(DEVICE, "tv")["joined"] == "tv"


def test_the_tv_check_points_pw_cli_at_the_screens_runtime_dir(screens, docker):
    # Found live: the TV screen's container has no XDG_RUNTIME_DIR, so the
    # bare check said "Host is down" and no device was ever offered the TV.
    screens.open(DEVICE, 1280, 720, 60)
    assert screens.home(DEVICE)["join"][0]["screen"] == "tv"
    tv = [cmd for name, cmd in docker.execs if name == TV_SCREEN]
    assert tv and tv[-1][:2] == ["env", "XDG_RUNTIME_DIR=/run/couchdogs"]


def test_tv_readiness_is_cached_briefly(screens, docker, clock):
    screens.open(DEVICE, 1280, 720, 60)
    before = sum(1 for name, _ in docker.execs if name == TV_SCREEN)
    for _ in range(5):
        screens.home(DEVICE)
    assert sum(1 for name, _ in docker.execs if name == TV_SCREEN) - before == 1


def test_join_a_tv_without_a_picture_is_409_over_http(server, docker):
    request(server + "/screens", "POST", {"device": DEVICE, "width": 1280, "height": 720, "fps": 60})
    docker.no_picture.add(TV_SCREEN)
    assert request(server + f"/screens/{DEVICE}/join", "POST", {"screen": "tv"}) == (
        409, {"error": "the TV is not on"})


# --- the TV joins a device's screen (M6c step 2) -----------------------------

OTHER = "d00000000beef"
VIEWER = "couchdogs-tv-watch"
MB = 1024**2


def test_viewer_spec_body():
    name, body = viewer.viewer_spec(DEVICE, 1003, {"IMAGE_PREFIX": "", "IMAGE_TAG": "local"})
    assert name == VIEWER
    assert body["Image"] == "couchdogs-viewer:local"
    assert body["Hostname"] == VIEWER  # windows are matched to containers by host name
    labels = body["Labels"]
    assert labels["couchdogs.screen"] == "tv" and labels["couchdogs.app"] == "watch"
    assert labels["couchdogs.appid"] == "1003" and labels["couchdogs.watch"] == DEVICE
    assert int(labels["couchdogs.started"]) > 0
    hc = body["HostConfig"]
    assert hc["Memory"] == hc["MemorySwap"] == 256 * MB
    assert hc["IpcMode"] == "host"  # ximagesink's MIT-SHM, as every app
    assert hc["Init"] is True
    assert hc.get("Devices", []) == []
    assert subpaths(body) == {
        ("couchdogs-tv-x11", None, "/tmp/.X11-unix"),
        ("couchdogs-tv-run", None, "/run/couchdogs"),
        ("couchdogs-screens", f"{DEVICE}/run", "/run/watch"),
    }
    watched = [m for m in hc["Mounts"] if m["Target"] == "/run/watch"][0]
    assert watched["ReadOnly"] is True
    assert {"WATCH_PIPEWIRE=/run/watch/pipewire-0", "DISPLAY=:0",
            "XDG_RUNTIME_DIR=/run/couchdogs",
            "PULSE_SERVER=unix:/run/couchdogs/pulse/native"} <= set(body["Env"])


def test_tv_home_lists_the_devices_with_a_picture(screens, docker, clock):
    screens.open(DEVICE, 1280, 720, 60, name="Living room handheld")
    screens.open(OTHER, 1280, 720, 60)
    home = screens.tv_home()
    assert "apps" in home and home["joined"] is None
    assert home["join"] == [{"screen": OTHER, "title": "Device beef", "front_title": None,
                             "away_minutes": None},
                            {"screen": DEVICE, "title": "Living room handheld",
                             "front_title": None, "away_minutes": None}]
    docker.no_picture.add(f"couchdogs-screen-{OTHER}")
    clock.now += 5  # past the cached answer
    assert [j["screen"] for j in screens.tv_home()["join"]] == [DEVICE]


def test_a_device_joined_to_the_tv_is_not_offered_to_the_tv(screens):
    screens.open(DEVICE, 1280, 720, 60)
    screens.open(OTHER, 1280, 720, 60)
    screens.join(DEVICE, "tv")
    assert [j["screen"] for j in screens.tv_home()["join"]] == [OTHER]


def test_tv_join_shows_the_device_in_front(screens, tv, docker, padd):
    screens.open(DEVICE, 1280, 720, 60)
    home = screens.tv_join(DEVICE)
    assert home["joined"] == DEVICE
    assert docker.containers[VIEWER]["state"] == "running"
    appid = int(docker.containers[VIEWER]["labels"]["couchdogs.appid"])
    assert tv.screen.base == appid and tv.front() == "watch"
    assert tv.watching() == DEVICE
    assert ("front", "tv", VIEWER, "short") in padd.calls
    # padd routes the TV's pads to the watched device's front.
    assert joins_sent(padd)[-1] == {"tv": DEVICE}
    # The viewer labels the TV picture with the device's name.
    assert f"WATCH_NAME={screens._display(DEVICE)}" in created(docker)[VIEWER]["Env"]


def test_the_viewer_gets_a_free_appid(screens, tv, docker):
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")  # appid 1000
    screens.tv_join(DEVICE)
    assert docker.containers[VIEWER]["labels"]["couchdogs.appid"] == "1001"


def test_the_viewer_counts_toward_the_budget(screens, tv, docker):
    # 256 MB of viewer plus es-de (6 GB) leaves no room for Plex (4 GB) in 8 GB.
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    tv.launch("es-de")
    assert tv.launch("plex")["needs_stop"]


def test_a_full_budget_does_not_refuse_the_viewer(screens, tv, docker):
    # A viewer must never ask to stop the game it would show.
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")
    tv.budget = 6 * GB  # es-de fills it
    screens.tv_join(DEVICE)
    assert docker.containers[VIEWER]["state"] == "running"
    assert docker.containers[f"couchdogs-{DEVICE}-es-de"]["state"] == "running"


def test_tv_join_of_another_device_replaces_the_viewer(screens, tv, docker):
    screens.open(DEVICE, 1280, 720, 60)
    screens.open(OTHER, 1280, 720, 60)
    screens.tv_join(DEVICE)
    home = screens.tv_join(OTHER)
    assert home["joined"] == OTHER
    assert docker.containers[VIEWER]["labels"]["couchdogs.watch"] == OTHER
    assert [c for c in docker.named("stop") if c[1] == VIEWER]


def test_tv_join_refusals(screens, docker):
    with pytest.raises(screens_mod.ScreenError):
        screens.tv_join("tv")
    with pytest.raises(screens_mod.NoSuchScreen):
        screens.tv_join(DEVICE)
    screens.open(DEVICE, 1280, 720, 60)
    docker.no_picture.add(f"couchdogs-screen-{DEVICE}")
    with pytest.raises(screens_mod.ScreenUnavailable, match="no picture"):
        screens.tv_join(DEVICE)
    assert VIEWER not in docker.containers


def test_no_cycles(screens, docker):
    screens.open(DEVICE, 1280, 720, 60)
    screens.join(DEVICE, "tv")
    with pytest.raises(screens_mod.ScreenUnavailable, match="joined the TV"):
        screens.tv_join(DEVICE)
    screens.go_home(DEVICE)
    screens.tv_join(DEVICE)
    with pytest.raises(screens_mod.ScreenUnavailable, match="TV shows"):
        screens.join(DEVICE, "tv")
    assert screens.source(DEVICE)["screen"] == DEVICE


def test_tv_home_removes_the_viewer(screens, tv, docker, padd):
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    home = screens.tv_go_home()
    assert home["joined"] is None
    assert VIEWER not in docker.containers
    assert tv.front() is None and tv.screen.base == runner_mod.SHELL_APPID
    assert joins_sent(padd)[-1] == {}
    assert ("forget", VIEWER) in padd.calls


def test_an_exited_viewer_brings_the_tv_home(screens, tv, docker):
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    docker.containers[VIEWER]["state"] = "exited"  # the pipeline ended
    assert tv.watching() is None
    tv.reconcile()
    assert VIEWER not in docker.containers
    assert tv.front() is None and tv.screen.base == runner_mod.SHELL_APPID


def test_the_tv_goes_home_when_the_watched_screen_stops(screens, tv, docker, padd):
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    docker.containers[f"couchdogs-screen-{DEVICE}"]["state"] = "exited"
    screens.reconcile()
    assert tv.front() is None and VIEWER not in docker.containers
    assert joins_sent(padd)[-1] == {}


def test_launching_a_tv_app_ends_the_watch(screens, tv, docker):
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    tv.launch("es-de")
    assert tv.watching() is None
    tv.reconcile()  # the viewer behind the app goes
    assert VIEWER not in docker.containers


def test_watching_comes_back_after_a_runner_restart(env, screens, tv, docker, padd, clock):
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    again = runner_mod.Runner(env, docker, tv.screen, padd, clock=clock)
    assert again.front() == "watch" and again.watching() == DEVICE
    fresh = screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep,
                                spawn=lambda fn: fn(), tv=again)
    padd.calls.clear()
    fresh.reconcile()
    assert joins_sent(padd)[-1] == {"tv": DEVICE}
    assert fresh.tv_home()["joined"] == DEVICE


def test_a_watched_screen_is_not_stopped_idle(screens, tv, docker, clock):
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")  # an app keeps the TV on it
    screens.tv_join(DEVICE)
    screens.release(DEVICE)  # the handheld left; the TV still shows its screen
    for _ in range(3):
        clock.now += 20 * 60
        screens.reconcile()
    assert docker.containers[f"couchdogs-screen-{DEVICE}"]["state"] == "running"
    screens.tv_go_home()
    clock.now += 31 * 60
    screens.reconcile()
    assert f"couchdogs-screen-{DEVICE}" not in docker.containers


def test_a_missing_viewer_image_leaves_the_tv_home(screens, tv, docker):
    screens.open(DEVICE, 1280, 720, 60)
    docker.images.discard("couchdogs-viewer:local")
    with pytest.raises(runner_mod.RunnerError, match="couchdogs-viewer:local"):
        screens.tv_join(DEVICE)
    assert VIEWER not in docker.containers
    assert tv.front() is None


def test_a_failed_viewer_start_leaves_no_container(screens, tv, docker):
    screens.open(DEVICE, 1280, 720, 60)
    real_start = docker.start

    def failing(name):
        if name == VIEWER:
            raise runner_mod.DockerError(500, "cannot start")
        return real_start(name)
    docker.start = failing
    with pytest.raises(runner_mod.RunnerError):
        screens.tv_join(DEVICE)
    assert VIEWER not in docker.containers
    assert tv.front() is None


@pytest.mark.parametrize("raw, label", [
    ("Kid's handheld", "Kid's handheld"),
    ('  "quoted"\nname\t ', '"quoted"name'),
    ("x" * 500, "x" * 64),
    ("‮evil", "evil"),  # a bidi override is not text to show
    ("", None),
    ("   ", None),
    (42, None),
    (None, None),
])
def test_screen_name_label(screens, docker, raw, label):
    screens.open(DEVICE, 1280, 720, 60, name=raw)
    labels = docker.containers[f"couchdogs-screen-{DEVICE}"]["labels"]
    assert labels.get("couchdogs.name") == label


def test_a_reused_screen_keeps_its_name_while_the_device_streams(screens, docker):
    # ADR 0029: the name is a container label, so it is applied by making the
    # screen again; the same name (every launch of an unchanged device) reuses
    # the running one, and the five-minute keepalive of a renamed device that is
    # still streaming must not recreate anything under its live stream.
    screen = f"couchdogs-screen-{DEVICE}"
    created = lambda: [c[1] for c in docker.calls if c[0] == "create" and c[1] == screen]

    screens.open(DEVICE, 1280, 720, 60, name="First")
    assert len(created()) == 1
    screens.open(DEVICE, 1280, 720, 60, name="First")
    assert len(created()) == 1
    assert docker.containers[screen]["labels"]["couchdogs.name"] == "First"

    # Renamed while it streams: deferred, not made again (that would end its
    # owned stream: black picture, a restarted shell).
    screens.open(DEVICE, 1280, 720, 60, name="Second")
    assert len(created()) == 1
    assert docker.containers[screen]["labels"]["couchdogs.name"] == "First"
    assert screens._renames[DEVICE] == "Second"

    # A launch that sends no name (an older server, or none stored) keeps it.
    screens.open(DEVICE, 1280, 720, 60)
    assert docker.containers[screen]["labels"]["couchdogs.name"] == "First"


def test_a_rename_is_applied_when_the_device_comes_back(screens, docker):
    # The device left (release), so its screen is free: its next connect makes
    # the screen and the shell again with the new name. The volumes live outside
    # the containers, so nothing is lost.
    screen = f"couchdogs-screen-{DEVICE}"
    created = lambda: [c[1] for c in docker.calls if c[0] == "create" and c[1] == screen]

    screens.open(DEVICE, 1280, 720, 60, name="First")
    screens.open(DEVICE, 1280, 720, 60, name="Second")
    assert len(created()) == 1  # deferred while it streams
    screens.release(DEVICE)
    screens.open(DEVICE, 1280, 720, 60, name="Second")
    assert len(created()) == 2
    assert docker.containers[screen]["labels"]["couchdogs.name"] == "Second"
    assert screens._renames.get(DEVICE) is None


def test_a_rename_lands_after_an_idle_stop(screens, docker, clock):
    # N1: the idle stop leaves the screen stopped, not streaming, and the
    # owner's next connect is the normal case on the host (renamed in the
    # evening, used again the next day). A stopped screen is free: it is made
    # again with the new name, once.
    screen = f"couchdogs-screen-{DEVICE}"
    created = lambda: [c[1] for c in docker.calls if c[0] == "create" and c[1] == screen]

    screens.open(DEVICE, 1280, 720, 60, name="First")
    screens.open(DEVICE, 1280, 720, 60, name="Second")
    assert len(created()) == 1  # deferred while it streams
    screens.release(DEVICE)
    deadline = screens._idle_at[DEVICE]
    clock.now += screens.idle_seconds + 1
    screens._stop_if_still_idle(DEVICE, deadline)
    assert screen not in docker.containers

    screens.open(DEVICE, 1280, 720, 60, name="Second")
    assert len(created()) == 2
    assert docker.containers[screen]["labels"]["couchdogs.name"] == "Second"
    assert screens._renames.get(DEVICE) is None


def test_a_restart_keeps_a_rename_off_a_live_stream(env, screens, docker, padd, clock, tv):
    # N2: a runner restart arms the idle timer of every running screen it finds,
    # a live stream's included, so `_idle_at` cannot say the owner is away (I1
    # again). The keepalive that follows must not make the screen again under
    # the stream; the rename lands once the device has left.
    screen = f"couchdogs-screen-{DEVICE}"
    created = lambda: [c[1] for c in docker.calls if c[0] == "create" and c[1] == screen]

    screens.open(DEVICE, 1280, 720, 60, name="First")
    fresh = screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep,
                                spawn=lambda fn: fn(), budget_lock=tv._budget_lock, tv=tv)
    fresh.reconcile()  # the restart finds the running screen and arms its timer
    fresh.open(DEVICE, 1280, 720, 60, name="Second")  # the five-minute keepalive
    assert len(created()) == 1
    assert docker.containers[screen]["labels"]["couchdogs.name"] == "First"
    assert fresh._renames[DEVICE] == "Second"

    fresh.release(DEVICE)
    fresh.open(DEVICE, 1280, 720, 60, name="Second")
    assert len(created()) == 2
    assert docker.containers[screen]["labels"]["couchdogs.name"] == "Second"


def test_a_rename_waits_for_a_device_joined_to_the_screen(screens, docker):
    # N4: the owner left, but another device still watches the screen through a
    # join. Making it again would send that device home, so the rename waits
    # until the joiner has gone too.
    screen = f"couchdogs-screen-{DEVICE}"
    created = lambda: [c[1] for c in docker.calls if c[0] == "create" and c[1] == screen]

    screens.open(DEVICE, 1280, 720, 60, name="First")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    screens.join(OTHER, DEVICE)
    screens.release(DEVICE)
    screens.open(DEVICE, 1280, 720, 60, name="Second")
    assert len(created()) == 1
    assert docker.containers[screen]["labels"]["couchdogs.name"] == "First"
    assert screens._renames[DEVICE] == "Second"

    screens._leave(OTHER)
    screens.release(DEVICE)
    screens.open(DEVICE, 1280, 720, 60, name="Second")
    assert len(created()) == 2
    assert docker.containers[screen]["labels"]["couchdogs.name"] == "Second"


def test_a_rename_waits_for_a_screen_with_an_app_on_it(screens, docker, capsys):
    # Making the screen again would take the app's display away, so a screen
    # somebody is playing on keeps the old name, the deferral is logged once (not
    # every keepalive), and the next free connect applies it.
    screen = f"couchdogs-screen-{DEVICE}"
    screens.open(DEVICE, 1280, 720, 60, name="First")
    docker.add(f"couchdogs-plex-{DEVICE}", {"couchdogs.screen": DEVICE, "couchdogs.app": "plex"})

    screens.release(DEVICE)
    screens.open(DEVICE, 1280, 720, 60, name="Second")
    screens.open(DEVICE, 1280, 720, 60, name="Second")  # a keepalive: same line, not a new one
    assert docker.containers[screen]["labels"]["couchdogs.name"] == "First"
    assert capsys.readouterr().err.count("renamed while an app runs on it") == 1

    docker.containers[f"couchdogs-plex-{DEVICE}"]["state"] = "exited"
    screens.release(DEVICE)
    screens.open(DEVICE, 1280, 720, 60, name="Second")
    assert docker.containers[screen]["labels"]["couchdogs.name"] == "Second"


def test_tv_join_over_http(server, docker):
    assert request(server + "/screens", "POST", {"device": DEVICE, "width": 1280,
                                                  "height": 720, "fps": 60,
                                                  "name": "Handheld"})[0] == 200
    code, home = request(server + "/home")
    assert code == 200 and home["join"] == [{"screen": DEVICE, "title": "Handheld",
                                             "front_title": None, "away_minutes": None}]
    assert home["joined"] is None
    assert request(server + "/join", "POST", {"screen": OTHER})[0] == 404
    assert request(server + "/join", "POST", {"screen": "../x"})[0] == 400
    assert request(server + "/join", "POST", {})[0] == 400
    code, home = request(server + "/join", "POST", {"screen": DEVICE})
    assert code == 200 and home["joined"] == DEVICE
    assert request(server + f"/screens/{DEVICE}/join", "POST", {"screen": "tv"})[0] == 409
    code, home = request(server + "/home", "POST", {})
    assert code == 200 and home["joined"] is None
    assert VIEWER not in docker.containers


def test_a_pass_during_a_watch_switch_leaves_the_viewer_alone(screens, tv, docker):
    # Final review I2: switching devices removes the old viewer before the new
    # one starts, under the launch lock; a pass in that gap must not go Home
    # (and remove the new viewer). The next free pass still does.
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    with tv._launch_lock:
        del docker.containers[VIEWER]  # the old viewer gone, the new one not yet started
        tv.reconcile()
        assert tv.front() == "watch"
    tv.reconcile()
    assert tv.front() is None and tv.screen.base == runner_mod.SHELL_APPID


# --- Toasts and front titles (M6c3) ----------------------------------------

class Pills:
    """The screens' pill sockets (ADR 0033): the runner sends one JSON datagram
    per notice, and a test reads them instead of a `docker exec` per toast."""

    def __init__(self, env):
        self.tv = Path(env["TV_RUN_DIR"])
        self.root = Path(env["SCREENS_DIR"])
        self.socks = {}
        self.queues = {}

    def path(self, screen):
        run = self.tv if screen == "tv" else self.root / screen / "run"
        return run / screens_mod.PILL_SOCKET

    def open(self, screen):
        if screen not in self.socks:
            path = self.path(screen)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                path.unlink()
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            sock.bind(str(path))
            sock.settimeout(0.2)
            self.socks[screen] = sock
            self.queues[screen] = []
        return self.socks[screen]

    def drain(self):
        for screen, sock in self.socks.items():
            try:
                while True:
                    self.queues[screen].append((screen, json.loads(sock.recv(4096))))
            except (socket.timeout, BlockingIOError):
                pass

    def wait(self, screen, count=1, timeout=2.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.drain()
            if len(self.queues[screen]) >= count:
                break
            time.sleep(0.01)
        return self.queues[screen]

    def all(self):
        self.drain()
        return [item for queue in self.queues.values() for item in queue]

    def clear(self):
        self.queues = {screen: [] for screen in self.socks}

    def toasts(self):
        return [(screen, notice["text"], notice["seconds"])
                for screen, notice in self.all() if notice["op"] == "toast"]


@pytest.fixture
def pills(env):
    box = Pills(env)
    for screen in ("tv", DEVICE, OTHER, NO_TV_OTHER):
        box.open(screen)
    yield box
    for sock in box.socks.values():
        sock.close()


def toasts(pills):
    return pills.toasts()


def test_a_join_and_a_leave_each_toast_the_shared_screen(screens, docker, pills):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.join(DEVICE, "tv")
    assert toasts(pills) == [("tv", "Handheld joined", 4)]
    screens.go_home(DEVICE)
    assert sorted(toasts(pills)[1:]) == [(DEVICE, "Left the TV", 4),
                                         ("tv", "Handheld left", 4)]


def test_the_tv_joining_a_device_toasts_that_device(screens, docker, pills):
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    screens.tv_go_home()
    assert toasts(pills) == [("tv", f"Left {screens._display(DEVICE)}", 4),
                              (DEVICE, "The TV joined", 4),
                              (DEVICE, "The TV left", 4)]


def test_signing_out_every_browser_toasts_every_other_home(server, screens, docker, pills):
    # ADR 0031: a new secret ends every session, so every other live home is
    # told why it has to sign in again (the household's, like ADR 0029's
    # settings changes), and never the screen that asked.
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    code = screens.tv.household.show()
    token = screens.tv.household.login(code)
    assert screens.tv.household.session_ok(token)
    assert request(server + f"/screens/{DEVICE}/household/signout", "POST", {}) == (200, {})
    assert not screens.tv.household.session_ok(token)
    assert toasts(pills) == [("tv", "Handheld signed out every browser", 4)]
    pills.clear()

    # From the TV's own card (the bare path): named, and the TV is not told.
    assert request(server + "/household/signout", "POST", {}) == (200, {})
    assert toasts(pills) == [(DEVICE, "The TV signed out every browser", 4)]
    pills.clear()

    # From the LAN page: no screen, so every live home hears it.
    assert request(server + "/household/signout", "POST", {"page": True}) == (200, {})
    assert toasts(pills) == [("tv", "The Couchdogs page signed out every browser", 4),
                              (DEVICE, "The Couchdogs page signed out every browser", 4)]
    # A device id that is not one changes nothing and says nothing.
    assert request(server + "/screens/nope/household/signout", "POST", {})[0] == 400
    assert len(toasts(pills)) == 2


def test_a_toast_is_one_json_datagram_with_the_text_as_data(screens, pills):
    # ADR 0033: no process per toast and no shell string, just a JSON object the
    # screen's pill daemon reads.
    screens.open(DEVICE, 1280, 720, 60, name="Bob's; rm -rf /")
    screens.join(DEVICE, "tv")
    notices = pills.wait("tv")
    assert notices[-1] == ("tv", {"op": "toast", "text": "Bob's; rm -rf / joined", "seconds": 4})


def test_a_failing_toast_is_logged_and_the_join_still_succeeds(env, docker, padd, clock, tv, capsys):
    # No pill socket at all (an older screen image, or the daemon restarting):
    # the notice is lost, the join it announces is not.
    s = screens_mod.Screens(env, docker, padd, clock=clock, tv=tv, spawn=lambda fn: fn())
    s.open(DEVICE, 1280, 720, 60)
    assert s.join(DEVICE, "tv")["joined"] == "tv"
    assert s.source(DEVICE)["screen"] == "tv"
    assert "no pill" in capsys.readouterr().err


def test_front_title_is_the_app_in_front(screens, tv):
    assert tv.front_title() is None
    tv.launch("es-de")
    assert tv.front_title() == "EmulationStation"
    tv.go_home()
    assert tv.front_title() is None


def test_join_entries_carry_the_front_title(screens, tv):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    tv.launch("plex")
    tv_home = screens.tv_home()
    assert tv_home["join"] == [{"screen": DEVICE, "title": "Handheld",
                                "front_title": None, "away_minutes": None}]
    home = screens.home(DEVICE)
    assert home["join"] == [{"screen": "tv", "title": "The TV",
                             "front_title": "Plex", "away_minutes": None}]
    tv.stop("plex")  # the budget fits one of the two
    screens.runner(DEVICE).launch("es-de")
    assert screens.tv_home()["join"][0]["front_title"] == "EmulationStation"


def test_a_toast_runs_on_its_own_thread(env, docker, padd, clock, tv, pills):
    started = []
    s = screens_mod.Screens(env, docker, padd, clock=clock, tv=tv, spawn=started.append)
    s.toast("tv", "hello")
    assert len(started) == 1 and toasts(pills) == []  # queued, not run
    started[0]()
    assert toasts(pills) == [("tv", "hello", 4)]


# --- a busy launch -----------------------------------------------------------

def test_busy_join_is_true_between_two_screens_with_a_picture(screens, tv):
    screens.open(DEVICE, 1280, 720, 60)
    screens.open(OTHER, 1280, 720, 60)
    tv.launch("plex")
    with pytest.raises(runner_mod.RunnerBusy) as e:
        screens.runner(DEVICE).launch("plex")
    assert e.value.busy == {"screen": "tv", "title": "Plex", "join": True, "own": False}
    tv.stop("plex")  # the budget fits one of the two
    screens.runner(OTHER).launch("es-de")
    with pytest.raises(runner_mod.RunnerBusy) as e:
        tv.launch("es-de")
    assert e.value.busy == {"screen": OTHER, "title": "EmulationStation", "join": True, "own": False}
    # Device to device too (ADR 0025): the app runs on a screen this one can join.
    with pytest.raises(runner_mod.RunnerBusy) as e:
        screens.runner(DEVICE).launch("es-de")
    assert e.value.busy["join"] is True and e.value.busy["screen"] == OTHER


def test_busy_join_needs_a_picture(screens, tv, docker):
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")
    docker.no_picture.add(f"couchdogs-screen-{DEVICE}")
    with pytest.raises(runner_mod.RunnerBusy) as e:
        tv.launch("es-de")
    assert e.value.busy["join"] is False


def test_busy_over_http_and_own(server, screens, tv, env):
    add_recipe(env, "calc",
               "id: calc\ntitle: Calc\nimage: couchdogs-es-de:local\nmem_limit: 1g\ncopies: many\n")
    screens.open(DEVICE, 1280, 720, 60)
    tv.launch("calc")
    code, body = request(server + f"/screens/{DEVICE}/launch", "POST", {"app_id": "calc"})
    assert code == 409
    assert body["busy"] == {"screen": "tv", "title": "Calc", "join": True, "own": True}
    code, body = request(server + f"/screens/{DEVICE}/launch", "POST", {"app_id": "calc", "own": True})
    assert (code, body) == (200, {"started": "calc"})


def test_busy_join_is_false_where_the_join_would_be_refused(screens, tv):
    screens.open(DEVICE, 1280, 720, 60)
    screens.join(DEVICE, "tv")
    assert screens._join_ok("tv", DEVICE) is False  # it shows the TV
    screens.go_home(DEVICE)
    screens.tv_join(DEVICE)
    assert screens._join_ok(DEVICE, "tv") is False  # the TV shows it


# --- NVIDIA (ADR 0023) -----------------------------------------------------------

NVIDIA_REQUEST = [{"Driver": "nvidia", "Count": -1,
                   "Capabilities": [["gpu", "graphics", "display", "video", "compute", "utility"]]}]


def test_nvidia_device_screen_and_shell_ask_the_toolkit_for_the_gpu(env, docker, padd, clock, tv):
    env["GPU_VENDOR"] = "nvidia"
    nvidia = screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep, spawn=lambda fn: fn(),
                      budget_lock=tv._budget_lock, tv=tv)
    nvidia.open(DEVICE, 1280, 720, 60)
    bodies = created(docker)
    assert bodies[f"couchdogs-screen-{DEVICE}"]["HostConfig"]["DeviceRequests"] == NVIDIA_REQUEST
    assert bodies[f"couchdogs-{DEVICE}-shell"]["HostConfig"]["DeviceRequests"] == NVIDIA_REQUEST


@pytest.mark.parametrize("vendor", [None, "", "amd", "intel"])
def test_other_vendors_leave_the_screen_and_shell_bodies_alone(env, docker, padd, clock, tv, vendor):
    if vendor is not None:
        env["GPU_VENDOR"] = vendor
    plain = screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep, spawn=lambda fn: fn(),
                     budget_lock=tv._budget_lock, tv=tv)
    plain.open(DEVICE, 1280, 720, 60)
    for name in (f"couchdogs-screen-{DEVICE}", f"couchdogs-{DEVICE}-shell"):
        assert "DeviceRequests" not in created(docker)[name]["HostConfig"]


def test_nvidia_viewer_has_no_gpu_request():
    # The viewer draws in software and gets no GPU device today.
    _, body = viewer.viewer_spec(DEVICE, 1003, {"IMAGE_PREFIX": "", "IMAGE_TAG": "local"})
    assert "DeviceRequests" not in body["HostConfig"]


# --- Review of the join branch (ADR 0025) ---------------------------------


def test_a_screen_someone_joined_does_not_stop_under_them(screens, docker, clock):
    screens.open(DEVICE, 1280, 720, 60)
    screens.open(OTHER, 1280, 720, 60)
    screens.join(DEVICE, OTHER)
    screens.release(OTHER)  # its owner left; DEVICE still plays there
    clock.now += 40 * 60
    screens.reconcile()
    assert docker.containers[f"couchdogs-screen-{OTHER}"]["state"] == "running"
    # Once the joiner leaves too, the usual idle time runs from then.
    screens.release(DEVICE)
    clock.now += 29 * 60
    screens.reconcile()
    assert docker.containers[f"couchdogs-screen-{OTHER}"]["state"] == "running"
    clock.now += 2 * 60
    screens.reconcile()
    assert f"couchdogs-screen-{OTHER}" not in docker.containers


def test_away_minutes_count_from_the_release_while_the_tv_watches(screens, clock):
    screens.open(DEVICE, 1280, 720, 60)
    screens.open(OTHER, 1280, 720, 60)
    screens.release(OTHER)
    screens.tv_join(OTHER)  # keeps the screen alive, but its owner is still away
    clock.now += 10 * 60
    screens.reconcile()
    away = {j["screen"]: j["away_minutes"] for j in screens.home(DEVICE)["join"]}
    assert away[OTHER] == 10


def test_a_screen_found_at_start_has_no_made_up_leave_time(env, docker, padd, clock, tv):
    first = screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep,
                     spawn=lambda fn: fn(), budget_lock=tv._budget_lock, tv=tv)
    first.open(DEVICE, 1280, 720, 60)
    first.open(OTHER, 1280, 720, 60)
    clock.now += 60 * 60  # both still connected when the runner restarts
    again = screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep,
                     spawn=lambda fn: fn(), budget_lock=tv._budget_lock, tv=tv)
    again.reconcile()
    away = {j["screen"]: j["away_minutes"] for j in again.home(DEVICE)["join"]}
    assert away[OTHER] is None


def test_a_device_the_tv_shows_is_not_offered_the_tv(screens):
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    assert [j["screen"] for j in screens.home(DEVICE)["join"]] == []


def test_the_tv_cannot_show_a_test_screen(screens, docker):
    screens.open(DEVICE, 1280, 720, 60, test=True)
    with pytest.raises(screens_mod.ScreenError, match="test screen"):
        screens.tv_join(DEVICE)
    assert VIEWER not in docker.containers


# --- Who may join (ADR 0027) ------------------------------------------------

def test_every_screen_takes_joins_by_default_and_only_the_tv_home_says_tv(screens):
    screens.open(DEVICE, 1280, 720, 60)
    assert screens.tv_home()["joinable"] is True and screens.tv_home()["tv"] is True
    home = screens.home(DEVICE)
    assert home["joinable"] is True and "tv" not in home


def test_a_device_closed_to_joins_is_not_offered_and_cannot_be_joined(screens, tv):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    screens.join(OTHER, DEVICE)
    home = screens.set_joinable(DEVICE, False)
    assert home["joinable"] is False
    # The join already there ends: the phone is back on its own screen.
    assert screens.home(OTHER)["joined"] is None
    assert [j["screen"] for j in screens.home(OTHER)["join"]] == ["tv"]
    assert DEVICE not in [j["screen"] for j in screens.tv_home()["join"]]
    with pytest.raises(screens_mod.ScreenUnavailable, match="does not take joins"):
        screens.join(OTHER, DEVICE)
    with pytest.raises(screens_mod.ScreenUnavailable, match="does not take joins"):
        screens.tv_join(DEVICE)
    assert screens._join_ok(OTHER, DEVICE) is False  # a busy card offers no Join
    screens.set_joinable(DEVICE, True)
    assert screens.join(OTHER, DEVICE)["joined"] == DEVICE


def test_closing_a_watched_device_brings_the_tv_home(screens, tv):
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")
    screens.tv_join(DEVICE)
    screens.set_joinable(DEVICE, False)
    assert screens.tv_home()["joined"] is None


def test_the_tv_closed_to_joins_sends_its_joiners_home(screens, tv):
    screens.open(DEVICE, 1280, 720, 60)
    screens.join(DEVICE, "tv")
    assert screens.set_joinable("tv", False)["joinable"] is False
    assert screens.home(DEVICE)["joined"] is None
    assert screens.home(DEVICE)["join"] == []
    with pytest.raises(screens_mod.ScreenUnavailable):
        screens.join(DEVICE, "tv")
    # Its own home still shows devices it may watch: the setting is about others.
    assert [j["screen"] for j in screens.tv_home()["join"]] == [DEVICE]


def test_joinable_over_http_and_kept_over_a_restart(server, screens, env, docker, padd, clock, tv):
    screens.open(DEVICE, 1280, 720, 60)
    assert request(server + "/settings", "POST", {"joinable": False})[1]["joinable"] is False
    assert request(server + "/settings", "POST", {"joinable": "no"})[0] == 400
    assert request(server + "/settings", "POST", {})[0] == 400
    code, home = request(server + f"/screens/{DEVICE}/settings", "POST", {"joinable": False})
    assert code == 200 and home["joinable"] is False and "tv" not in home
    assert request(server + "/screens/nope/settings", "POST", {"joinable": False})[0] in (400, 404)
    fresh = screens_mod.Screens(env, docker, padd, clock=clock, tv=tv)
    assert fresh.settings.joinable("tv") is False and fresh.settings.joinable(DEVICE) is False
    assert fresh.settings.joinable(OTHER) is True


def test_a_settings_body_that_is_wrong_in_one_place_changes_nothing(server, screens):
    # ADR 0029 review M4: the values are all checked before any is written, so a
    # mixed body cannot leave the file half changed.
    screens.open(DEVICE, 1280, 720, 60)
    code, home = request(server + "/settings", "POST", {"joinable": False, "clock": "13h"})
    assert code == 400
    assert screens.settings.joinable("tv") is True
    assert screens.settings.clock() == "24h"
    code, home = request(server + "/settings", "POST", {"group_by_kind": "yes", "clock": "12h"})
    assert code == 400
    assert screens.settings.clock() == "24h"
    assert screens.settings.group_by_kind() is False


def test_about_does_not_cache_a_failed_inspect(server, screens, docker):
    # One Docker error must not pin "unknown" for the life of the runner
    # (ADR 0029 review M7).
    real = docker.image_inspect

    def broken(image):
        raise screens_mod.DockerError(0, "docker is not answering")

    docker.image_inspect = broken
    code, home = request(server + "/home")
    assert code == 200 and home["about"]["version"] == "unknown"
    docker.image_inspect = real
    code, home = request(server + "/home")
    assert code == 200 and home["about"]["version"] == "local"


def test_about_names_a_release_by_number_and_a_build_by_its_commit(server, screens, docker):
    # Settings showed "Version local" on a host-built install: the commit says
    # which code runs, and a release says its number even though CI labels the
    # commit too. A manual CI run labels the branch name, which is no version.
    runner = "couchdogs-runner:local"
    docker.images.add(runner)
    cases = [
        ({"org.opencontainers.image.revision": "de3998f1c2a4b5d6e7f8"}, "de3998f", None),
        ({"org.opencontainers.image.version": "1.2.0",
          "org.opencontainers.image.revision": "de3998f1c2a4b5d6e7f8"}, "1.2.0", "de3998f"),
        ({"org.opencontainers.image.version": "main",
          "org.opencontainers.image.revision": "de3998f1c2a4b5d6e7f8"}, "de3998f", None),
        ({}, "local", None),
    ]
    for labels, shown, revision in cases:
        docker.image_labels[runner] = labels
        screens._about_view = None
        code, home = request(server + "/home")
        assert code == 200 and home["about"]["version"] == shown, labels
        # A release names its version and still says which commit it is; a
        # build's version is already the commit, so it gets no second line.
        assert home["about"].get("revision") == revision, labels


def test_about_does_not_hold_the_screens_lock_across_the_inspect(screens, docker):
    # It is a Docker call: holding the screens lock across it would stall every
    # join and home on other threads (ADR 0029 review M7). A slow inspect must
    # not delay another screen's home.
    import threading
    import time

    screens.open(DEVICE, 1280, 720, 60)
    real = docker.image_inspect
    started = threading.Event()

    # Only the first inspect is slow: a device's home asks for About too, and
    # its own (fast) inspect must not wait behind the TV's slow one.
    def slow(image):
        if "couchdogs-runner" in image and not started.is_set():
            started.set()
            time.sleep(0.3)
        return real(image)

    docker.image_inspect = slow
    worker = threading.Thread(target=screens.tv_home, daemon=True)
    worker.start()
    try:
        assert started.wait(2)
        begin = time.time()
        screens.home(DEVICE)
        elapsed = time.time() - begin
        worker.join(5)
        assert not worker.is_alive()
        assert elapsed < 0.2
    finally:
        docker.image_inspect = real


def test_the_household_settings_ride_on_every_home(server, screens, env):
    # ADR 0029: the page groups its apps and draws its clock from these, so every
    # home carries them, and every Settings page shows About.
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    code, home = request(server + "/home")
    assert code == 200
    assert home["settings"] == {"group_by_kind": False, "clock": "24h", "voice_languages": [],
                                "voice_remote": False, "button_labels": "auto"}
    # The runner image's tag is the version here (a clone: ADR 0029); the LAN
    # page's port comes from WEB_PORT, and WEB_URL names the address when set.
    assert home["about"] == {"version": "local", "web": {"port": 8970, "address": None}}

    code, device_home = request(server + f"/screens/{DEVICE}/home")
    assert code == 200 and device_home["settings"] == {"group_by_kind": False, "clock": "24h",
                                                       "voice_languages": [], "voice_remote": False,
                                                       "button_labels": "auto"}
    assert device_home["about"] == home["about"]
    # The device's own name for its Settings page; the TV-only rows key on "tv".
    assert device_home["name"] == "Handheld" and "tv" not in device_home
    # Its id, as the paired list has it, so Devices can mark this one.
    assert device_home["device"] == DEVICE


def test_any_home_sets_the_household_settings_and_every_other_home_hears(server, screens, env, docker, pills):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    code, home = request(server + "/settings", "POST", {"group_by_kind": True, "clock": "12h"})
    assert code == 200 and home["settings"] == {"group_by_kind": True, "clock": "12h",
                                                 "voice_languages": [], "voice_remote": False,
                                                 "button_labels": "auto"}
    # Written where a restart finds them, like the join setting.
    assert screens.settings.group_by_kind() is True and screens.settings.clock() == "12h"
    fresh = screens_mod.Screens(env, docker, screens.padd, clock=screens.clock, tv=screens.tv)
    assert fresh.settings.group_by_kind() is True and fresh.settings.clock() == "12h"
    # All homes are equal: the TV's change is told to the devices, never to itself.
    assert toasts(pills) == [(DEVICE,
                               "The TV grouped apps by kind and set the clock to 12-hour", 4)]
    pills.clear()

    # A paired device is the household's too (the owner wanted its Settings
    # page full): it sets them, and the TV says who changed its home.
    code, body = request(server + f"/screens/{DEVICE}/settings", "POST", {"clock": "24h"})
    assert code == 200 and body["settings"]["clock"] == "24h"
    assert screens.settings.clock() == "24h"
    assert toasts(pills) == [("tv", "Handheld set the clock to 24-hour", 4)]
    code, _ = request(server + f"/screens/{DEVICE}/settings", "POST", {"group_by_kind": False})
    assert code == 200 and toasts(pills)[1:] == [
        ("tv", "Handheld stopped grouping apps", 4)]
    # The same value again changes nothing, so it says nothing.
    assert request(server + f"/screens/{DEVICE}/settings", "POST", {"group_by_kind": False})[0] == 200
    assert len(toasts(pills)) == 2
    # Its own setting still works there.
    assert request(server + f"/screens/{DEVICE}/settings", "POST", {"joinable": False})[0] == 200

    # A value that is neither of the two is refused, and changes nothing.
    assert request(server + "/settings", "POST", {"clock": "13h"})[0] == 400
    assert request(server + "/settings", "POST", {"group_by_kind": "yes"})[0] == 400
    assert request(server + "/settings", "POST", {"joinable": None})[0] == 400
    assert screens.settings.clock() == "24h" and screens.settings.group_by_kind() is False


def test_a_home_sets_the_button_labels_and_a_bad_family_is_refused(server, screens, env, pills):
    # ADR 0046: the labels are the household's, like the clock, so one home's
    # change reaches every screen and survives a restart.
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    code, home = request(server + "/settings", "POST", {"button_labels": "playstation"})
    assert code == 200 and home["settings"]["button_labels"] == "playstation"
    assert screens.settings.button_labels() == "playstation"
    fresh = screens_mod.Screens(env, screens.docker, screens.padd, clock=screens.clock, tv=screens.tv)
    assert fresh.settings.button_labels() == "playstation"
    assert toasts(pills) == [(DEVICE, "The TV changed the button labels", 4)]
    pills.clear()
    # A value outside the four is refused and changes nothing.
    assert request(server + "/settings", "POST", {"button_labels": "atari"})[0] == 400
    assert screens.settings.button_labels() == "playstation"
    assert request(server + "/settings", "POST", {"button_labels": 1})[0] == 400


def test_the_room_card_names_where_each_app_runs(screens, tv):
    # The budget covers every screen, so the card says where (ADR 0027).
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.runner(DEVICE).launch("es-de")
    answer = tv.launch("plex")
    assert answer["needs_stop"] == ["es-de"] and answer["stop_on"] == {"es-de": "Handheld"}
    answer = screens.runner(DEVICE).launch("plex")
    assert answer["stop_on"] == {"es-de": "this screen"}


# --- Who watches a screen, and stopping one (M6c's last item) ----------------
#
# The watcher could always go Home on its own screen; now the screen being
# watched can end it, from its own Join page, so nobody walks to the other
# device. Every home gets this, the TV's home too.


def test_a_device_home_lists_the_tv_and_the_devices_watching_it(screens):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    screens.open(THIRD, 1280, 720, 60, name="Alarm clock")
    assert screens.home(DEVICE)["watchers"] == []
    screens.join(THIRD, DEVICE)
    screens.join(OTHER, DEVICE)
    screens.tv_join(DEVICE)
    # The TV first, then by title; a screen never lists itself.
    assert screens.home(DEVICE)["watchers"] == [
        {"screen": "tv", "title": "The TV"},
        {"screen": THIRD, "title": "Alarm clock"},
        {"screen": OTHER, "title": "Phone"},
    ]
    # Which screens it can join is a different list, unchanged by watching.
    assert [j["screen"] for j in screens.home(DEVICE)["join"]] == [THIRD, OTHER]


def test_the_tv_home_lists_the_devices_joined_to_it(screens):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    assert screens.tv_home()["watchers"] == []
    screens.join(OTHER, "tv")
    screens.join(DEVICE, "tv")
    assert screens.tv_home()["watchers"] == [{"screen": DEVICE, "title": "Handheld"},
                                              {"screen": OTHER, "title": "Phone"}]
    # The TV never watches itself.
    assert screens.tv_home()["watchers"][0]["screen"] != "tv"


def test_a_test_screen_is_never_listed_as_a_watcher(screens):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Test rig", test=True)
    # Only the server could ask this: a test screen is never offered a join,
    # but the list it would appear on must never show it either.
    screens.join(OTHER, DEVICE)
    assert screens.home(DEVICE)["watchers"] == []
    screens.join(OTHER, "tv")
    assert screens.tv_home()["watchers"] == []


def test_a_device_home_stops_a_device_watching_it(screens, docker, padd, pills):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    screens.join(OTHER, DEVICE)
    pills.wait(DEVICE)  # the join's own toast, before it is forgotten
    docker.execs.clear()
    pills.clear()
    home = screens.unshare(DEVICE, OTHER)
    assert home["watchers"] == []
    # Its stream shows its own screen again on the server's next source poll,
    # and padd's map has no join, so its pads go back to it.
    assert screens.source(OTHER)["screen"] == OTHER
    assert joins_sent(padd)[-1] == {}
    # The watcher is told why (it lost the picture without pressing anything);
    # the screen that stopped it hears nothing, since a person there pressed it.
    assert toasts(pills) == [(OTHER, "Handheld stopped sharing", 4)]


def test_the_tv_stops_watching_a_device_from_that_devices_home(screens, tv, docker, padd, pills):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.tv_join(DEVICE)
    pills.wait(DEVICE)  # the join's own toast, before it is forgotten
    docker.execs.clear()
    pills.clear()
    home = screens.unshare(DEVICE, "tv")
    assert home["watchers"] == []
    # The TV goes Home exactly as its own Home would: viewer gone, pads back.
    assert VIEWER not in docker.containers
    assert tv.watching() is None and tv.front() is None
    assert joins_sent(padd)[-1] == {}
    # Told on the TV, which lost its picture; not on the device.
    assert toasts(pills) == [("tv", "Handheld stopped sharing", 4)]


def test_stopping_a_watcher_that_left_changes_nothing(screens, docker, padd, pills):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    before = screens.home(DEVICE)
    docker.execs.clear()
    padd.calls.clear()
    # A double press, and a "tv" that is not watching: harmless, no error, and
    # the answer is this home unchanged.
    assert screens.unshare(DEVICE, OTHER)["watchers"] == before["watchers"]
    assert screens.unshare(DEVICE, "tv")["watchers"] == []
    assert toasts(pills) == [] and joins_sent(padd) == []
    # A device watching another screen is not this one's to stop.
    screens.join(OTHER, "tv")
    assert screens.unshare(DEVICE, OTHER)["watchers"] == []
    assert screens.source(OTHER)["screen"] == "tv"


def test_unshare_over_http(server, screens):
    for device, name in ((DEVICE, "Handheld"), (OTHER, "Phone")):
        assert request(server + "/screens", "POST", {"device": device, "width": 1280,
                                                     "height": 720, "fps": 60,
                                                     "name": name})[0] == 200
    screens.join(DEVICE, OTHER)
    code, home = request(server + f"/screens/{OTHER}/unshare", "POST", {"screen": DEVICE})
    assert code == 200 and home["watchers"] == []
    # A double press answers the same, with no error.
    assert request(server + f"/screens/{OTHER}/unshare", "POST", {"screen": DEVICE})[0] == 200
    # Unknown or malformed screens are bad requests, like /join's.
    assert request(server + f"/screens/{OTHER}/unshare", "POST", {"screen": "kitchen"}) == (
        400, {"error": "unknown screen: 'kitchen'"})
    assert request(server + f"/screens/{OTHER}/unshare", "POST", {})[0] == 400
    assert request(server + "/screens/kitchen/unshare", "POST", {"screen": DEVICE})[0] == 400
    # The TV's own home, bare: it stops a device watching it, and knows a
    # watcher that is not one.
    code, home = request(server + "/unshare", "POST", {"screen": DEVICE})
    assert code == 200 and home["watchers"] == []
    assert request(server + "/unshare", "POST", {"screen": 7})[0] == 400
    assert request(server + f"/screens/{DEVICE}/unshare", "POST", {"screen": OTHER})[0] == 200


# --- An install with no TV (ADR 0032) ----------------------------------------
#
# `TV=off` in .env means compose left screen-tv and the TV's shell out. The
# household (store, wizard, settings, the sign-in code) is still this object's,
# and every device home still works; everything that watched or drove the TV
# screen is skipped.

NO_TV_OTHER = "d0123456789ac"


@pytest.fixture
def no_tv_env(env):
    return {**env, "TV": "off"}


@pytest.fixture
def no_tv_tv(no_tv_env, docker, padd, clock):
    # The household's runner: no screen, no TV.
    return runner_mod.Runner(no_tv_env, docker, FakeScreen(), padd, clock=clock)


@pytest.fixture
def no_tv_screens(no_tv_env, docker, padd, clock, no_tv_tv):
    return screens_mod.Screens(no_tv_env, docker, padd, clock=clock, sleep=clock.sleep,
                               spawn=lambda fn: fn(), budget_lock=no_tv_tv._budget_lock,
                               tv=no_tv_tv)


@pytest.fixture
def no_tv_server(no_tv_tv, no_tv_screens):
    srv = api.make_api(no_tv_tv, "127.0.0.1", 0, screens=no_tv_screens)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_no_tv_runner_has_no_screen(no_tv_tv, docker, padd):
    # Nothing to reconcile and no front to report, so a pass costs nothing:
    # no X call, no Docker call, and padd is never told a TV front.
    assert no_tv_tv.has_screen is False
    no_tv_tv.reconcile()
    assert docker.calls == [] and padd.calls == []
    assert no_tv_tv.go_home()["apps"] is not None  # no screen: the household home


def test_no_tv_home_is_404(no_tv_server, no_tv_screens, docker):
    assert request(no_tv_server + "/home") == (404, {"error": "this install has no TV"})
    assert request(no_tv_server + "/home", "POST", {})[0] == 404
    assert request(no_tv_server + "/join", "POST", {"screen": DEVICE})[0] == 404
    assert request(no_tv_server + "/settings", "POST", {"clock": "12h"})[0] == 404
    # The TV shell's own launch and stop: no screen to start an app on.
    assert request(no_tv_server + "/launch", "POST", {"app_id": "es-de"}) == (404, {"error": "this install has no TV"})
    assert request(no_tv_server + "/stop", "POST", {"app_id": "es-de"})[0] == 404
    with pytest.raises(screens_mod.NoSuchScreen):
        no_tv_screens.tv_home()
    # None of those asked Docker about a TV screen that does not exist.
    assert all(name != TV_SCREEN for name, _cmd in docker.execs)


def test_no_tv_device_home_lists_no_tv(no_tv_server, no_tv_screens):
    assert request(no_tv_server + "/screens", "POST",
                   {"device": DEVICE, "width": 1280, "height": 720, "fps": 60})[0] == 200
    code, home = request(no_tv_server + f"/screens/{DEVICE}/home")
    assert code == 200 and home["join"] == []
    assert "tv" not in home  # the page's TV-only rows stay away
    # Another device's screen is still offered, and can be joined.
    no_tv_screens.open(NO_TV_OTHER, 1280, 720, 60, name="Handheld")
    assert [j["screen"] for j in no_tv_screens.home(DEVICE)["join"]] == [NO_TV_OTHER]
    assert no_tv_screens.join(DEVICE, NO_TV_OTHER)["joined"] == NO_TV_OTHER
    # The TV is not a screen here: joining it says so instead of waiting for
    # a picture that can never come.
    with pytest.raises(screens_mod.NoSuchScreen):
        no_tv_screens.join(DEVICE, "tv")


def test_no_tv_a_device_stops_another_device_watching_it(no_tv_server, no_tv_screens):
    no_tv_screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    no_tv_screens.open(NO_TV_OTHER, 1280, 720, 60, name="Phone")
    no_tv_screens.join(NO_TV_OTHER, DEVICE)
    assert no_tv_screens.home(DEVICE)["watchers"] == [{"screen": NO_TV_OTHER, "title": "Phone"}]
    assert request(no_tv_server + f"/screens/{DEVICE}/unshare", "POST",
                   {"screen": NO_TV_OTHER})[0] == 200
    assert no_tv_screens.home(DEVICE)["watchers"] == []
    # With no TV there is no TV home to stop anything from.
    assert request(no_tv_server + "/unshare", "POST", {"screen": NO_TV_OTHER})[0] == 404


def test_no_tv_settings_reach_every_device_home(no_tv_screens, docker, pills):
    no_tv_screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    no_tv_screens.open(NO_TV_OTHER, 1280, 720, 60)
    docker.execs.clear()
    home = no_tv_screens.set_settings(DEVICE, {"clock": "12h"})
    assert home["settings"]["clock"] == "12h"
    assert toasts(pills) == [(NO_TV_OTHER,
                               "Handheld set the clock to 12-hour", 4)]
    assert all(name != TV_SCREEN for name, _cmd in docker.execs)


def test_no_tv_household_store_and_code_work_from_a_device(no_tv_server, docker):
    assert request(no_tv_server + "/screens", "POST",
                   {"device": DEVICE, "width": 1280, "height": 720, "fps": 60})[0] == 200
    # The store is the household's, from a device's shell.
    code, store = request(no_tv_server + f"/screens/{DEVICE}/store")
    assert code == 200 and isinstance(store["apps"], list)
    # The wizard and the sign-in code too: no TV means the wizard opens on the
    # first device that connects.
    code, household = request(no_tv_server + f"/screens/{DEVICE}/household")
    assert code == 200 and "wizard" in household
    assert request(no_tv_server + f"/screens/{DEVICE}/household/code", "POST", {})[0] == 200
    # A device's own setting still works, and no toast goes to a TV screen.
    docker.execs.clear()
    assert request(no_tv_server + f"/screens/{DEVICE}/settings", "POST",
                   {"joinable": False})[0] == 200
    assert all(name != TV_SCREEN for name, _cmd in docker.execs)


def test_no_tv_control_api_is_off(no_tv_tv, docker):
    # Every control route restarts or homes the TV's screen (ADR 0032).
    assert api.make_control(no_tv_tv, docker,
                            {"TV": "off", "TV_CONTROL_TOKEN": "t0ken-for-tests-0123456789"}) is None


# --- the notify API and the Controls hint (ADR 0033) ------------------------

def test_a_notice_reaches_the_screen_s_pill_socket(screens, pills):
    assert screens.notify(DEVICE, {"op": "toast", "text": "Hello", "seconds": 4})
    assert pills.wait(DEVICE)[-1] == (DEVICE, {"op": "toast", "text": "Hello", "seconds": 4.0})
    # The pill's own bounds, checked here so a bad datagram is not only the
    # daemon's line: an empty text or a length nobody waits for is refused.
    assert not screens.notify(DEVICE, {"op": "toast", "text": " ", "seconds": 4})
    assert not screens.notify(DEVICE, {"op": "toast", "text": "Hi", "seconds": 61})
    assert not screens.notify(DEVICE, {"op": "dance"})
    # A long text is cut, not refused.
    assert screens.notify(DEVICE, {"op": "toast", "text": "x" * 400, "seconds": 4})
    assert len(pills.wait(DEVICE)[-1][1]["text"]) == 200


def test_a_notice_to_a_missing_pill_is_logged_and_never_raises(env, docker, padd, clock, tv, capsys):
    s = screens_mod.Screens(env, docker, padd, clock=clock, tv=tv, spawn=lambda fn: fn())
    assert s.notify("tv", {"op": "toast", "text": "Lost", "seconds": 4}) is False
    assert "no pill" in capsys.readouterr().err


def test_the_controls_hint_is_shown_once_per_screen(screens, pills):
    screens.open(DEVICE, 1280, 720, 60)
    screens.hint(DEVICE)
    notices = pills.wait(DEVICE)
    assert notices[-1] == (DEVICE, {"op": "toast", "text": screens_mod.HINT_TEXT,
                                    "seconds": screens_mod.HINT_SECONDS})
    assert screens.settings.hinted(DEVICE)
    screens.hint(DEVICE)
    assert len([1 for _screen, notice in pills.all() if notice["op"] == "toast"]) == 1


def _shows_front(screens, device):
    """Gamescope focuses the front app's window, then the 1 s pass sees it."""
    runner = screens.runner(device)
    runner.screen.focused = lambda: runner._front_appid
    runner.reconcile()


def test_an_app_gives_the_screen_its_hint_once_its_window_shows(screens, pills):
    # Not at the launch: Steam's window came up 7 s later, just as a 6 s hint
    # sent at the launch ran out, so the hint read as a flash (2026-11-19).
    screens.open(DEVICE, 1280, 720, 60)
    assert screens.launch(DEVICE, "es-de").get("started") == "es-de"
    screens.runner(DEVICE).reconcile()  # started, its window not focused yet
    assert pills.wait(DEVICE, count=0, timeout=0.1) == []
    _shows_front(screens, DEVICE)
    notices = pills.wait(DEVICE)
    assert notices[-1][1]["text"] == screens_mod.HINT_TEXT
    # Opening it again is not the first time: nothing more to say.
    screens.go_home(DEVICE)
    screens.runner(DEVICE).reconcile()
    pills.clear()
    screens.launch(DEVICE, "es-de")
    _shows_front(screens, DEVICE)
    screens.toast(DEVICE, "after")  # a later notice must not be the only one wait() sees
    notices = pills.wait(DEVICE)
    assert [notice for _screen, notice in notices if notice.get("text") == screens_mod.HINT_TEXT] == []


def test_the_tv_gets_its_hint_when_its_app_shows(screens, pills, tv):
    tv.launch("es-de")
    assert pills.wait("tv", count=0, timeout=0.1) == []
    tv.screen.focus = tv._front_appid
    tv.reconcile()
    assert pills.wait("tv")[-1][1]["text"] == screens_mod.TV_HINT_TEXT


def test_a_launch_that_waits_for_room_does_not_hint_yet(screens, pills, tv):
    screens.open(DEVICE, 1280, 720, 60)
    tv.launch("plex")
    # es-de and plex need more than the budget together: the answer asks for a
    # stop first, so no app has opened and nothing is shown.
    answer = screens.launch(DEVICE, "es-de")
    assert "needs_stop" in answer
    assert pills.wait(DEVICE, count=0, timeout=0.1) == []


def test_a_full_pill_socket_never_blocks_a_notice(screens, tmp_path, monkeypatch):
    # A hung daemon stops reading: its queue fills, and a blocking sendto would
    # hold the runner's thread (and padd's hold worker behind it) for ever.
    import socket as socket_mod
    path = tmp_path / "pill.sock"
    hung = socket_mod.socket(socket_mod.AF_UNIX, socket_mod.SOCK_DGRAM)
    hung.bind(str(path))
    monkeypatch.setattr(screens, "pill_socket", lambda screen: path)
    try:
        results = [screens.notify(DEVICE, {"op": "toast", "text": "x" * 200, "seconds": 4})
                   for _ in range(2000)]
        assert results[0] is True and results[-1] is False
    finally:
        hung.close()


def test_no_tv_drops_tv_notices_and_its_hint(no_tv_screens, capsys):
    s = no_tv_screens
    assert s.notify("tv", {"op": "toast", "text": "Hi", "seconds": 4}) is False
    s.hint("tv")
    assert not s.settings.hinted("tv")
    assert "no pill" not in capsys.readouterr().err  # dropped, not a failure


# --- the TV's volume (ADR 0038 part 3) ---------------------------------------

def test_volume_state_and_step():
    out = "Volume: front-left: 32768 /  50% / -18.06 dB,   front-right: 32768 /  50% / -18.06 dB\n"
    assert screens_mod._volume_state(out, "Mute: no\n") == (50, False)
    assert screens_mod._volume_state(out, "Mute: yes\n") == (50, True)
    assert screens_mod._volume_state("No sink", "Mute: no") is None
    assert screens_mod._volume_after("up", 98, True) == (100, False)  # never past 100, unmutes
    assert screens_mod._volume_after("down", 3, False) == (0, False)
    assert screens_mod._volume_after("mute", 40, False) == (40, True)
    assert screens_mod._volume_after("mute", 40, True) == (40, False)


def _pactl_tv(docker, level=50, muted=False):
    """The TV screen's pactl, as far as the volume needs it."""
    state = {"level": level, "muted": muted}
    plain = docker.exec

    def exec_(name, cmd, user="root", timeout=30):
        if name == TV_SCREEN and cmd[:3] == screens_mod.TV_PACTL:
            docker.execs.append((name, list(cmd)))
            args = cmd[3:]
            if args[0] == "get-sink-volume":
                return 0, f"Volume: front-left: 1 /  {state['level']}% / 0 dB\n"
            if args[0] == "get-sink-mute":
                return 0, f"Mute: {'yes' if state['muted'] else 'no'}\n"
            if args[0] == "set-sink-volume":
                state["level"] = int(args[2].rstrip("%"))
            if args[0] == "set-sink-mute":
                state["muted"] = args[2] == "1"
            return 0, ""
        return plain(name, cmd, user, timeout)
    docker.exec = exec_
    return state


def test_volume_keys_move_the_tv_sink_and_show_a_level(screens, docker, pills):
    state = _pactl_tv(docker, level=50, muted=True)
    assert screens.volume("up") == {"volume": 55, "muted": False}
    assert state == {"level": 55, "muted": False}
    assert pills.wait("tv")[-1] == ("tv", {"op": "level", "label": "Volume", "value": 0.55,
                                           "seconds": screens_mod.VOLUME_SECONDS})
    assert screens.volume("mute") == {"volume": 55, "muted": True}
    assert pills.wait("tv", count=2)[-1][1]["label"] == "Muted"
    # Every pactl call ran with the TV's runtime dir, or it finds no server.
    assert all(cmd[:2] == ["env", f"XDG_RUNTIME_DIR={screens_mod.RUN_DIR}"]
               for name, cmd in docker.execs if "pactl" in cmd)


def test_volume_at_the_top_writes_nothing(screens, docker):
    _pactl_tv(docker, level=100)
    assert screens.volume("up") == {"volume": 100, "muted": False}
    assert not any(cmd[3:4] == ["set-sink-volume"] for _name, cmd in docker.execs)


def test_volume_refuses_bad_changes_and_a_dead_sound(screens, docker):
    with pytest.raises(screens_mod.ScreenError):
        screens.volume("louder")
    docker.exec = lambda name, cmd, user="root", timeout=30: (1, "Connection failure")
    with pytest.raises(screens_mod.ScreenUnavailable):
        screens.volume("up")


def test_no_tv_has_no_volume(no_tv_screens):
    with pytest.raises(screens_mod.NoSuchScreen):
        no_tv_screens.volume("up")


def test_a_level_notice_is_checked_like_the_others():
    assert screens_mod._notice({"op": "level", "label": "Volume", "value": 1.7, "seconds": 2}) == \
        {"op": "level", "label": "Volume", "value": 1.0, "seconds": 2.0}
    assert screens_mod._notice({"op": "level", "label": "", "value": 0.5, "seconds": 2}) is None
    assert screens_mod._notice({"op": "level", "label": "V", "value": True, "seconds": 2}) is None
    assert screens_mod._notice({"op": "level", "label": "V", "value": 0.5, "seconds": 99}) is None


def test_notice_listen():
    assert screens_mod._notice({"op": "listen", "label": " Listening… ", "seconds": 12}) == \
        {"op": "listen", "label": "Listening…", "seconds": 12.0}
    assert screens_mod._notice({"op": "listen", "label": "", "seconds": 12}) is None
    assert screens_mod._notice({"op": "listen", "label": "x" * 41, "seconds": 12}) == \
        {"op": "listen", "label": "x" * 40, "seconds": 12.0}


def test_the_tv_hint_names_only_what_its_pads_do():
    # A pad on the TV's own screen goes Home with Guide only; a lone Back held
    # goes Home only for a device's pads (padd/router.py).
    assert "Back" not in screens_mod.hint_text("tv")
    assert "Esc" not in screens_mod.hint_text("tv")
    assert "Back" in screens_mod.hint_text(DEVICE)
    assert "Esc" in screens_mod.hint_text(DEVICE)
    # The names follow the family in use (ADR 0046).
    assert screens_mod.hint_text("tv", "playstation") == "Hold PS for Home"
    assert screens_mod.hint_text(DEVICE, "nintendo") == "Hold Home, A or Esc for Home"


# --- Settings > Resolution (ADR 0034) ---------------------------------------

def _tv_screen_says(env, size="1920x1080", modes=("3840x2160", "2560x1440", "1920x1080", "1280x720")):
    """What the TV's screen writes at its start (images/screen/entry.sh)."""
    run_dir = Path(env["TV_RUN_DIR"])
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "tv-size").write_text(size + "\n")
    (run_dir / "tv-modes").write_text("".join(m + "\n" for m in modes))
    return run_dir


def test_the_tv_home_offers_the_sizes_its_tv_shows(env, screens):
    _tv_screen_says(env, modes=("3840x2160", "1920x1080", "1280x720"))
    assert screens.tv_home()["picture"] == {"size": "1920x1080", "sizes": ["1920x1080", "3840x2160"]}


def test_a_tv_whose_modes_are_unknown_is_offered_no_size(env, screens):
    # Before the screen first started, or an output it could not read: no
    # size the TV may not show is ever offered.
    assert screens.tv_home()["picture"] == {"size": None, "sizes": []}


def test_a_new_picture_size_is_saved_and_restarts_the_tv_screen(env, screens, tv, docker):
    run_dir = _tv_screen_says(env)
    tv._start = lambda fn: fn()
    home = screens.set_settings("tv", {"picture_size": "3840x2160"})
    assert (run_dir / "picture-size").read_text() == "3840x2160\n"
    assert screens.settings.picture_size() == "3840x2160"
    assert ("restart", TV_SCREEN) in docker.calls
    assert home["tv"] is True  # the TV's home, for the page to redraw


def test_the_size_the_tv_already_shows_does_not_restart_it(env, screens, tv, docker):
    run_dir = _tv_screen_says(env)
    tv._start = lambda fn: fn()
    screens.set_settings("tv", {"picture_size": "1920x1080"})
    assert (run_dir / "picture-size").read_text() == "1920x1080\n"
    assert ("restart", TV_SCREEN) not in docker.calls


@pytest.mark.parametrize("body", [
    {"picture_size": "2560x1600"},           # not one of the row's sizes
    {"picture_size": "1280x720"},            # the TV shows it, the row does not offer it
    {"picture_size": 1080},
    {"picture_size": "3840x2160", "clock": "12h"},  # a restart rides on nothing else
])
def test_a_size_the_row_does_not_offer_changes_nothing(env, screens, tv, docker, body):
    run_dir = _tv_screen_says(env)
    with pytest.raises(screens_mod.ScreenError):
        screens.set_settings("tv", body)
    assert not (run_dir / "picture-size").exists()
    assert screens.settings.picture_size() is None
    assert screens.settings.clock() == "24h"
    assert ("restart", TV_SCREEN) not in docker.calls


def test_a_tv_that_does_not_list_4k_is_not_offered_it(env, screens):
    _tv_screen_says(env, modes=("1920x1080",))
    with pytest.raises(screens_mod.ScreenError):
        screens.set_settings("tv", {"picture_size": "3840x2160"})


def test_a_device_has_no_picture_size(env, screens, docker):
    _tv_screen_says(env)
    screens.open(DEVICE, 1280, 720, 60)
    with pytest.raises(screens_mod.ScreenError):
        screens.set_settings(DEVICE, {"picture_size": "3840x2160"})
    assert "picture" not in screens.home(DEVICE)


def test_the_picked_size_is_written_again_at_the_runner_s_start(env, screens, docker, padd, clock, tv):
    # settings.json is the record: a tv-run volume made again (compose down -v)
    # gets the pick back before the screen's next start.
    run_dir = _tv_screen_says(env)
    tv._start = lambda fn: fn()
    screens.set_settings("tv", {"picture_size": "3840x2160"})
    (run_dir / "picture-size").unlink()
    screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep, tv=tv)
    assert (run_dir / "picture-size").read_text() == "3840x2160\n"


def test_picture_size_over_http(server, env, tv, docker):
    _tv_screen_says(env)
    tv._start = lambda fn: fn()
    code, home = request(server + "/settings", "POST", {"picture_size": "2560x1440"})
    assert code == 200 and home["picture"]["sizes"] == ["1920x1080", "2560x1440", "3840x2160"]
    assert request(server + "/settings", "POST", {"picture_size": "640x480"})[0] == 400
    assert request(server + f"/screens/{DEVICE}/settings", "POST", {"picture_size": "1920x1080"})[0] in (400, 404)


def test_a_screen_that_dies_under_a_stream_is_started_again(screens, docker, clock):
    # Gamescope crashed as the server's capture left it for a join (2026-11-20):
    # the device's leave had no screen to come back to.
    screens.open(DEVICE, 1280, 720, 60)
    screen, shell = f"couchdogs-screen-{DEVICE}", f"couchdogs-{DEVICE}-shell"
    docker.containers[screen]["state"] = "exited"
    screens.reconcile()
    assert docker.containers[screen]["state"] == "running"
    assert docker.containers[shell]["state"] == "running"


def test_a_released_or_idle_stopped_screen_is_not_started_again(screens, docker, clock):
    screens.open(DEVICE, 1280, 720, 60)
    screens.release(DEVICE)
    clock.now += 31 * 60
    screens.reconcile()  # the idle stop
    screen = f"couchdogs-screen-{DEVICE}"
    assert screen not in docker.containers
    screens.reconcile()
    assert screen not in docker.containers


# --- Freezing the apps nobody can see (ADR 0037) ----------------------------

def state_of(docker, screen, app="es-de"):
    return docker.containers[f"couchdogs-{screen}-{app}"]["state"]


def frozen_in_front(screens, docker, clock, screen):
    """es-de in front of `screen`, its device gone, frozen out of sight."""
    screens.open(screen, 1280, 720, 60)
    screens.runner(screen).launch("es-de")
    screens.release(screen)
    screens.reconcile()  # the pass that sees nobody looking
    clock.now += runner_mod.FREEZE_AFTER
    screens.reconcile()
    assert state_of(docker, screen) == "paused"


class WhenUnpaused(Docker):
    """Notes `what()` at each unpause: what the rest of the house could see then."""

    def __init__(self, root, what):
        super().__init__(root)
        self.what, self.seen_at_unpause = what, []

    def unpause(self, name):
        self.seen_at_unpause.append((name, self.what()))
        super().unpause(name)


def test_an_app_behind_the_front_is_frozen_even_while_its_device_streams(screens, docker, clock):
    # Seen is the app in front, not the screen: YouTube left behind the home
    # must not play on while its owner browses the home (the owner's ruling).
    screens.open(DEVICE, 1280, 720, 60)
    runner = screens.runner(DEVICE)
    runner.launch("es-de")
    runner.go_home()
    screens.reconcile()
    clock.now += runner_mod.FREEZE_AFTER - 1
    screens.reconcile()
    assert state_of(docker, DEVICE) == "running"  # Home and straight back costs nothing
    clock.now += 1
    screens.reconcile()
    assert state_of(docker, DEVICE) == "paused"
    assert runner.state()["apps"][0]["paused"] is True


def test_the_app_in_front_of_a_streamed_screen_runs(screens, docker, clock):
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")
    for _ in range(3):
        clock.now += runner_mod.FREEZE_AFTER
        screens.reconcile()
    assert state_of(docker, DEVICE) == "running"


def test_the_app_in_front_of_a_screen_its_device_left_is_frozen_and_stopped_awake(
        screens, docker, clock):
    frozen_in_front(screens, docker, clock, DEVICE)
    # The idle stop wakes it first: it writes its config on the way out, and
    # Docker removes it.
    clock.now += screens.idle_seconds + 1
    screens.reconcile()
    name = f"couchdogs-{DEVICE}-es-de"
    assert [c[0] for c in docker.calls if c[0] in ("unpause", "stop") and c[1] == name] == [
        "unpause", "stop"]
    assert name not in docker.containers


def test_the_device_coming_back_thaws_its_front_before_the_stream(screens, docker, clock):
    frozen_in_front(screens, docker, clock, DEVICE)
    # open() answers the server before it starts the stream: the first frame is
    # a live one, and padd plugs the device's pads into a running app.
    screens.open(DEVICE, 1280, 720, 60)
    assert state_of(docker, DEVICE) == "running"
    clock.now += runner_mod.FREEZE_AFTER
    screens.reconcile()
    assert state_of(docker, DEVICE) == "running"


def test_a_join_thaws_the_front_before_the_join_exists(env, padd, clock, tv):
    screens = None
    docker = WhenUnpaused(Path(env["SCREENS_DIR"]), lambda: dict(screens._joins))
    tv.docker = docker
    screens = screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep,
                                  spawn=lambda fn: fn(), budget_lock=tv._budget_lock, tv=tv)
    screens.open(DEVICE, 1280, 720, 60)
    frozen_in_front(screens, docker, clock, OTHER)
    screens.join(DEVICE, OTHER)
    # The server's source poll shows that screen as soon as the join exists.
    assert docker.seen_at_unpause == [(f"couchdogs-{OTHER}-es-de", {})]
    for _ in range(3):
        clock.now += runner_mod.FREEZE_AFTER
        screens.reconcile()
    assert state_of(docker, OTHER) == "running"  # seen while DEVICE looks
    screens.go_home(DEVICE)
    screens.reconcile()
    clock.now += runner_mod.FREEZE_AFTER
    screens.reconcile()
    assert state_of(docker, OTHER) == "paused"  # nobody looks again


def test_the_tv_showing_a_screen_thaws_its_front_before_the_viewer(env, padd, clock, tv):
    screens = None
    docker = WhenUnpaused(Path(env["SCREENS_DIR"]), lambda: VIEWER in docker.containers)
    tv.docker = docker
    screens = screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep,
                                  spawn=lambda fn: fn(), budget_lock=tv._budget_lock, tv=tv)
    frozen_in_front(screens, docker, clock, DEVICE)
    screens.tv_join(DEVICE)
    assert docker.seen_at_unpause == [(f"couchdogs-{DEVICE}-es-de", False)]
    clock.now += runner_mod.FREEZE_AFTER
    screens.reconcile()
    assert state_of(docker, DEVICE) == "running"


def test_a_stopped_share_thaws_the_joiner_s_own_front_first(screens, docker, clock):
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")
    screens.open(OTHER, 1280, 720, 60)
    screens.join(DEVICE, OTHER)
    screens.reconcile()
    clock.now += runner_mod.FREEZE_AFTER
    screens.reconcile()
    # DEVICE's stream shows OTHER: its own screen is out of sight.
    assert state_of(docker, DEVICE) == "paused"
    screens.unshare(OTHER, DEVICE)
    assert state_of(docker, DEVICE) == "running"


def test_a_restarted_runner_knows_a_device_streams_from_its_source_poll(screens, docker, clock):
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")
    with screens._lock:
        screens._streaming.clear()  # a restart forgets who streams
    for _ in range(5):
        screens.source(DEVICE)  # the server asks every second while it streams
        clock.now += 3
        screens.reconcile()
    assert state_of(docker, DEVICE) == "running"
    clock.now += runner_mod.FREEZE_AFTER  # the polls stopped: the stream ended
    screens.reconcile()
    clock.now += runner_mod.FREEZE_AFTER
    screens.reconcile()
    assert state_of(docker, DEVICE) == "paused"


def test_the_tv_s_own_front_is_always_seen(screens, tv, docker, clock):
    tv.launch("es-de")
    for _ in range(3):
        clock.now += runner_mod.FREEZE_AFTER
        screens.reconcile()
        tv.reconcile()
    assert state_of(docker, "tv") == "running"
    tv.go_home()
    tv.reconcile()
    clock.now += runner_mod.FREEZE_AFTER
    tv.reconcile()
    assert state_of(docker, "tv") == "paused"
    # A device joining the TV sees its front (the home), not what is behind it.
    screens.open(DEVICE, 1280, 720, 60)
    screens.join(DEVICE, "tv")
    tv.reconcile()
    assert state_of(docker, "tv") == "paused"


def test_the_idle_stop_goes_on_when_its_app_was_woken_meanwhile(screens, docker, clock):
    frozen_in_front(screens, docker, clock, DEVICE)
    name = f"couchdogs-{DEVICE}-es-de"
    entry = docker.list({"couchdogs.screen": DEVICE})
    docker.unpause(name)  # woken between the list and the stop
    docker.list = lambda filters=None, **kw: entry  # the stop still reads it frozen
    clock.now += screens.idle_seconds + 1
    screens._stop(DEVICE)
    assert name not in docker.containers


# --- Typing from the LAN page (ADR 0038) ---------------------------------


class Inputs:
    """Stand-ins for each screen's couchdogs-input socket: what the runner sent."""

    def __init__(self, env):
        self.env = env
        self.socks = {}

    def path(self, screen):
        if screen == "tv":
            return Path(self.env["TV_RUN_DIR"]) / "input.sock"
        return Path(self.env["SCREENS_DIR"]) / screen / "run" / "input.sock"

    def open(self, screen):
        path = self.path(screen)
        path.parent.mkdir(parents=True, exist_ok=True)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        sock.bind(str(path))
        sock.settimeout(0.5)
        self.socks[screen] = sock

    def read(self, screen):
        out = []
        sock = self.socks[screen]
        sock.setblocking(False)
        try:
            while True:
                out.append(json.loads(sock.recv(4096)))
        except BlockingIOError:
            pass
        return out


@pytest.fixture
def inputs(env):
    box = Inputs(env)
    yield box
    for sock in box.socks.values():
        sock.close()


def test_typing_lists_the_tv_then_open_device_screens_but_never_a_test_one(screens):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Test rig", test=True)
    assert screens.typing_screens() == {"screens": [{"screen": "tv", "title": "The TV"},
                                                    {"screen": DEVICE, "title": "Handheld"}]}


def test_typed_text_goes_in_pieces_the_daemon_takes_and_a_newline_is_enter(screens, inputs):
    inputs.open("tv")
    text = "a" * 40 + "\nné"
    assert screens.type_into("tv", {"screen": "tv", "text": text}) == {"sent": 5}
    assert inputs.read("tv") == [
        {"op": "text", "text": "a" * 32, "dev": "web"},
        {"op": "text", "text": "a" * 8, "dev": "web"},
        {"op": "key", "vk": 0x0D, "down": True, "dev": "web"},
        {"op": "key", "vk": 0x0D, "down": False, "dev": "web"},
        {"op": "text", "text": "né", "dev": "web"},
    ]


def test_a_typed_key_is_one_press_on_that_device_screen(screens, inputs):
    screens.open(DEVICE, 1280, 720, 60)
    inputs.open(DEVICE)
    screens.type_into(DEVICE, {"key": "backspace"})
    assert inputs.read(DEVICE) == [{"op": "key", "vk": 0x08, "down": True, "dev": "web"},
                                   {"op": "key", "vk": 0x08, "down": False, "dev": "web"}]


@pytest.mark.parametrize("body", [
    {}, {"text": "a", "key": "enter"}, {"key": "f13"}, {"key": 13}, {"text": ""},
    {"text": "x" * 501}, {"text": "bell\a"}, {"text": 5},
])
def test_typing_refuses_anything_but_one_text_or_one_offered_key(screens, inputs, body):
    inputs.open("tv")
    with pytest.raises(screens_mod.ScreenError):
        screens.type_into("tv", body)
    assert inputs.read("tv") == []


def test_typing_into_a_closed_or_test_screen_is_404_and_no_daemon_is_409(server, screens, inputs):
    assert request(server + "/type", "POST", {"screen": DEVICE, "text": "hi"})[0] == 404
    screens.open(OTHER, 1280, 720, 60, test=True)
    assert request(server + "/type", "POST", {"screen": OTHER, "text": "hi"})[0] == 404
    # The TV with no input daemon listening: the text is not delivered.
    status, body = request(server + "/type", "POST", {"screen": "tv", "text": "hi"})
    assert status == 409 and "typing" in body["error"]
    inputs.open("tv")
    assert request(server + "/type", "POST", {"screen": "tv", "key": "up"}) == (200, {"sent": 2})
    assert request(server + "/typing")[1]["screens"][0] == {"screen": "tv", "title": "The TV"}


# --- the TV's "controller" field (ADR 0038 amendment) -----------------------


def test_tv_home_says_nothing_with_a_fresh_padd_count(screens):
    # padd holds a pad: something can drive the TV, whatever Bluetooth sees.
    screens.set_local(1, 0)
    assert screens.tv_home()["controller"] is None
    screens.set_local(0, 2)
    assert screens.tv_home()["controller"] is None


def test_tv_home_answers_off_with_zero_counts(screens):
    screens.set_local(0, 0)
    assert screens.tv_home()["controller"] == {"state": "off", "name": None}


def test_stale_padd_counts_count_as_zero(screens, clock):
    # padd is down: no pad works anyway, so the count is no longer evidence.
    screens.set_local(1, 0)
    clock.now += screens_mod.LOCAL_FRESH + 1
    assert screens.tv_home()["controller"] == {"state": "off", "name": None}


def test_every_home_lists_the_inputs_playing_on_it(screens, clock):
    screens.open(DEVICE, 1280, 720, 60)
    pad = {"kind": "pad", "player": 1, "battery": None, "charging": False}
    assert screens.tv_home()["inputs"] == [] and screens.home(DEVICE)["inputs"] == []
    screens.set_inputs(1, 0, {"tv": [pad], DEVICE: [dict(pad, battery=70)]})
    assert screens.tv_home()["inputs"] == [pad]
    assert screens.home(DEVICE)["inputs"] == [dict(pad, battery=70)]
    assert screens.tv_home()["controller"] is None  # the counts still feed it
    clock.now += screens_mod.LOCAL_FRESH + 1  # padd went quiet: no pad works
    assert screens.tv_home()["inputs"] == [] and screens.home(DEVICE)["inputs"] == []


def test_a_pad_without_a_kernel_battery_takes_bluezs_and_no_page_sees_its_address(screens):
    class Bt:
        def batteries(self):
            return {"AA:BB:CC:DD:EE:01": 64, "AA:BB:CC:DD:EE:02": 20}

    screens.bluetooth = Bt()
    pad = {"kind": "pad", "player": 1, "battery": None, "charging": False}
    screens.set_inputs(2, 0, {"tv": [
        dict(pad, address="AA:BB:CC:DD:EE:01"),
        dict(pad, player=2, battery=90, address="AA:BB:CC:DD:EE:02"),  # the kernel's first
        dict(pad, player=3, address="AA:BB:CC:DD:EE:03")]})  # BlueZ has none
    assert screens.tv_home()["inputs"] == [dict(pad, battery=64), dict(pad, player=2, battery=90),
                                           dict(pad, player=3)]


def test_a_device_home_never_has_the_controller_field(screens):
    screens.open(DEVICE, 1280, 720, 60)
    assert "controller" not in screens.home(DEVICE)


def test_the_tv_home_takes_the_bluetooth_state_when_nothing_is_plugged_in(screens):
    class Bt:
        def controller_state(self):
            return False, "pairing", "Pad"

    screens.bluetooth = Bt()
    screens.set_local(0, 0)
    assert screens.tv_home()["controller"] == {"state": "pairing", "name": "Pad"}


def test_a_paired_input_removes_the_controller_field(screens):
    class Bt:
        def controller_state(self):
            return True, "", None

    screens.bluetooth = Bt()
    screens.set_local(0, 0)
    assert screens.tv_home()["controller"] is None


def test_tv_home_says_nothing_before_padds_first_count(screens, clock):
    # A runner restart must not flash the panel while padd's first post is in
    # flight; padd down for LOCAL_FRESH still ends in "off".
    assert screens.tv_home()["controller"] is None
    clock.now += screens_mod.LOCAL_FRESH + 1
    assert screens.tv_home()["controller"] == {"state": "off", "name": None}


def test_freshness_ignores_a_wall_clock_jump(env, docker, padd, clock, tv):
    # A forward NTP step at boot (a box without a battery clock) must not make
    # a fresh count look stale: freshness is monotonic.
    mono = lambda: 100.0  # noqa: E731
    s = screens_mod.Screens(env, docker, padd, clock=clock, mono=mono, sleep=clock.sleep,
                            spawn=lambda fn: fn(), tv=tv)
    s.set_local(1, 0)
    clock.now += screens_mod.LOCAL_FRESH * 100
    assert s.tv_home()["controller"] is None


# --- the join ring's menu (ADR 0033) ----------------------------------------
#
# A joined device's own stream shows a ring; a tap opens this menu and a tap
# on an item does it. The runner builds the menu (it knows the joined screen
# and its front app) and carries out the item the server sends back.


def joined_pair(screens, front=None, app="es-de"):
    """DEVICE joined to OTHER; OTHER may have `app` in front."""
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    if front is not None:
        screens.runner(OTHER).launch(front)
    screens.join(DEVICE, OTHER)


def test_joined_menu_on_the_shell_offers_back_and_leave(screens, pills):
    joined_pair(screens)
    pills.clear()
    screens.menu(DEVICE)
    assert pills.wait(DEVICE)[-1] == (
        DEVICE, {"op": "menu",
                 "items": [{"id": "back", "text": "Back"},
                           {"id": "leave", "text": "Leave"}],
                 "seconds": screens_mod.MENU_SECONDS})
    assert screens._menus[DEVICE] == {"screen": OTHER, "app_id": None}


def test_joined_menu_offers_back_leave_and_close(env, screens, docker, pills):
    add_recipe(env, "youtube",
               "id: youtube\ntitle: YouTube\nimage: couchdogs-tube:local\nmem_limit: 1g\n")
    docker.images.add("couchdogs-tube:local")
    joined_pair(screens, "youtube")
    pills.clear()
    screens.menu(DEVICE)
    assert pills.wait(DEVICE)[-1] == (
        DEVICE, {"op": "menu",
                 "items": [{"id": "back", "text": "Back"},
                           {"id": "leave", "text": "Leave"},
                           {"id": "close", "text": "Close YouTube"}],
                 "seconds": screens_mod.MENU_SECONDS})
    assert screens._menus[DEVICE] == {"screen": OTHER, "app_id": "youtube"}


def test_menu_not_joined(screens, pills):
    screens.open(DEVICE, 1280, 720, 60)
    with pytest.raises(screens_mod.ScreenError):
        screens.menu(DEVICE)
    assert pills.wait(DEVICE, count=0, timeout=0.1) == []


def test_touch_menu_on_its_own_screen_offers_back_home_and_close(screens, pills):
    # ADR 0048, 0049: no pad, not joined, an app in front: the menu is the way
    # out and Back goes first, the same one a Guide press or the join ring's
    # menu gives.
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")
    pills.clear()
    screens.menu(DEVICE)
    assert pills.wait(DEVICE)[-1] == (
        DEVICE, {"op": "menu",
                 "items": [{"id": "back", "text": "Back"},
                           {"id": "home", "text": "Home"},
                           {"id": "close", "text": "Close EmulationStation"}],
                 "seconds": screens_mod.MENU_SECONDS})
    assert screens._menus[DEVICE] == {"screen": DEVICE, "app_id": "es-de"}


def test_touch_menu_home_leaves_the_app_running(screens, docker, pills):
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")
    screens.menu(DEVICE)
    pills.clear()
    home = screens.menu(DEVICE, "home")
    assert screens.runner(DEVICE).front() is None
    assert docker.containers[f"couchdogs-{DEVICE}-es-de"]["state"] == "running"
    assert DEVICE not in screens._menus
    assert pills.wait(DEVICE)[-1] == (DEVICE, {"op": "clear"})
    assert home["joined"] is None


def test_touch_menu_close_stops_the_app_in_front(screens, docker, pills):
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")
    screens.menu(DEVICE)
    pills.clear()
    screens.menu(DEVICE, "close")
    assert f"couchdogs-{DEVICE}-es-de" not in docker.containers
    assert screens.runner(DEVICE).front() is None
    assert DEVICE not in screens._menus
    assert pills.wait(DEVICE)[-1] == (DEVICE, {"op": "clear"})


def test_menu_back_sends_one_escape_tap_to_that_screen(screens, inputs, pills):
    # ADR 0049: Back is the remote's Back key, one Escape tap to the screen the
    # menu was opened for. Joined, that is the joined screen, not the device's
    # own one, and the join stays.
    joined_pair(screens, "es-de")
    inputs.open(OTHER)
    inputs.open(DEVICE)
    screens.menu(DEVICE)
    pills.clear()
    home = screens.menu(DEVICE, "back")
    assert inputs.read(OTHER) == [
        {"op": "key", "vk": 0x1B, "down": True, "dev": "web"},
        {"op": "key", "vk": 0x1B, "down": False, "dev": "web"},
    ]
    assert inputs.read(DEVICE) == []
    assert home["joined"] == OTHER
    assert DEVICE not in screens._menus
    assert pills.wait(DEVICE)[-1] == (DEVICE, {"op": "clear"})


def test_touch_menu_back_sends_escape_to_its_own_screen(screens, inputs, pills):
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")
    inputs.open(DEVICE)
    screens.menu(DEVICE)
    pills.clear()
    home = screens.menu(DEVICE, "back")
    assert inputs.read(DEVICE) == [
        {"op": "key", "vk": 0x1B, "down": True, "dev": "web"},
        {"op": "key", "vk": 0x1B, "down": False, "dev": "web"},
    ]
    # Back does not stop the app, and the shell does not come back.
    assert screens.runner(DEVICE).front() == "es-de"
    assert home["joined"] is None
    assert DEVICE not in screens._menus


def test_menu_back_without_a_note_does_nothing_but_clear(screens, inputs, pills):
    # A runner restart drops the note: Back cannot know which screen to tap, so
    # it only clears the pill and changes nothing.
    screens.open(DEVICE, 1280, 720, 60)
    inputs.open(DEVICE)
    home = screens.menu(DEVICE, "back")
    assert inputs.read(DEVICE) == []
    assert home["joined"] is None
    assert DEVICE not in screens._menus
    assert pills.wait(DEVICE)[-1] == (DEVICE, {"op": "clear"})


def test_menu_leave(screens, pills):
    joined_pair(screens)
    screens.menu(DEVICE)
    pills.wait(DEVICE)  # the open menu, before the queue is cleared
    pills.clear()
    home = screens.menu(DEVICE, "leave")
    # Exactly go_home's effects: the join ended, padd was told, and the device
    # hears "Left <screen>" (plus the menu's clear before it).
    assert home["joined"] is None
    assert screens.source(DEVICE)["screen"] == DEVICE
    assert joins_sent(screens.padd)[-1] == {}
    assert DEVICE not in screens._menus
    assert pills.wait(DEVICE)[0] == (DEVICE, {"op": "clear"})
    assert (DEVICE, "Left Phone", 4) in toasts(pills)


def test_menu_close(screens, docker, pills):
    joined_pair(screens, "es-de")
    screens.menu(DEVICE)
    pills.clear()
    home = screens.menu(DEVICE, "close")
    # The noted app goes, the device stays joined to that screen.
    assert f"couchdogs-{OTHER}-es-de" not in docker.containers
    assert home["joined"] == OTHER
    assert screens.source(DEVICE)["screen"] == OTHER
    assert DEVICE not in screens._menus
    assert pills.wait(DEVICE)[-1] == (DEVICE, {"op": "clear"})


def test_close_after_app_changed(env, screens, docker):
    # The front changed after the menu opened: only the app noted then is
    # stopped, and the app in front now is never the one a person named.
    docker.images.add("couchdogs-tube:local")
    joined_pair(screens, "es-de")
    screens.menu(DEVICE)
    assert screens._menus[DEVICE]["app_id"] == "es-de"
    screens.runner(OTHER).launch("tube")  # now in front, es-de runs behind it
    screens.menu(DEVICE, "close")
    assert f"couchdogs-{OTHER}-es-de" not in docker.containers
    assert docker.containers[f"couchdogs-{OTHER}-tube"]["state"] == "running"


def test_close_after_the_noted_app_stopped(screens, docker):
    joined_pair(screens, "es-de")
    screens.menu(DEVICE)
    screens.runner(OTHER).stop("es-de")
    screens.runner(OTHER).launch("plex")  # a different app in front now
    home = screens.menu(DEVICE, "close")
    # The noted app is gone: nothing is stopped, and the device stays joined.
    assert docker.containers[f"couchdogs-{OTHER}-plex"]["state"] == "running"
    assert home["joined"] == OTHER


def test_menu_item_without_open(screens, pills):
    # No note (a runner restart, or the join ended under the menu): the pill
    # is still told to clear, and nothing else happens to an unjoined device.
    screens.open(DEVICE, 1280, 720, 60)
    for item in ("leave", "close", "dismiss"):
        pills.clear()
        home = screens.menu(DEVICE, item)
        assert home["joined"] is None
        assert pills.wait(DEVICE)[-1] == (DEVICE, {"op": "clear"})
    assert DEVICE not in screens._menus


def test_menu_leave_without_note_still_leaves(screens, pills):
    # The runner restarted while the menu showed: Leave still ends the join.
    joined_pair(screens)
    home = screens.menu(DEVICE, "leave")
    assert home["joined"] is None
    assert screens.source(DEVICE)["screen"] == DEVICE


def test_a_join_that_ends_clears_the_open_menu(screens, pills):
    joined_pair(screens)
    screens.menu(DEVICE)
    pills.wait(DEVICE)
    pills.clear()
    screens.set_joinable(OTHER, False)  # closed to joins: the join ends here
    assert (DEVICE, {"op": "clear"}) in pills.wait(DEVICE)


def test_menu_dismiss(screens, pills):
    joined_pair(screens)
    screens.menu(DEVICE)
    pills.clear()
    home = screens.menu(DEVICE, "dismiss")
    assert home["joined"] == OTHER
    assert DEVICE not in screens._menus
    assert pills.wait(DEVICE)[-1] == (DEVICE, {"op": "clear"})


def test_a_join_change_drops_the_menu_note(screens):
    joined_pair(screens)
    screens.menu(DEVICE)
    screens.join(DEVICE, "tv")
    assert DEVICE not in screens._menus
    # And going Home drops it too.
    screens.join(DEVICE, OTHER)
    screens.menu(DEVICE)
    screens.go_home(DEVICE)
    assert DEVICE not in screens._menus


def test_notice_menu_validation():
    good = {"op": "menu", "seconds": 6,
            "items": [{"id": "leave", "text": "Leave"},
                      {"id": "close", "text": "Close YouTube"}]}
    assert screens_mod._notice(good) == good
    assert screens_mod._notice({**good, "items": [{"id": "stop", "text": "Stop"}]}) is None
    assert screens_mod._notice({**good, "items": [{"id": "leave", "text": "Leave"}] * 5}) is None
    assert screens_mod._notice({**good, "items": [{"id": "leave", "text": ""}]}) is None
    assert screens_mod._notice({**good, "items": [{"id": "leave", "text": "x" * 41}]}) is None
    assert screens_mod._notice({**good, "items": []}) is None
    assert screens_mod._notice({**good, "items": [{"id": "leave"}]}) is None


def test_close_text_keeps_the_chip_within_its_bound():
    assert screens_mod.close_text("YouTube") == "Close YouTube"
    long = screens_mod.close_text("x" * 60)
    assert len(long) == screens_mod.MAX_MENU_TEXT and long.endswith("\u2026")


def test_menu_over_http(server, screens):
    joined_pair(screens)
    assert request(server + f"/screens/{DEVICE}/menu", "POST", {})[0] == 200
    # A value the menu does not offer, or one that is not even a string, is a
    # bad request; the open note stays, so a right value can still follow.
    assert request(server + f"/screens/{DEVICE}/menu", "POST", {"item": "stop"})[0] == 400
    assert request(server + f"/screens/{DEVICE}/menu", "POST", {"item": 3})[0] == 400
    assert DEVICE in screens._menus
