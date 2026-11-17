"""A screen of its own per remote device (M6a Task 10): stack/runner/screens.py.

The fake Docker here answers the way the real one does for this code:
starting a screen container makes its PipeWire socket appear (the entry
script binds it), and `docker exec couchdogs-screen-D` is where focus
happens, because the runner has no X11 socket of a device screen mounted.
"""
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import api
import runner as runner_mod
import screens as screens_mod
import spec
import viewer
from test_runner import RECIPES, FakeDocker as BaseDocker, FakePadd, FakeScreen, app_labels

DEVICE = "d0123456789ab"
GB = 1024**3
SOCKET = "/run/couchdogs-screens"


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
    rdir = tmp_path / "recipes"
    rdir.mkdir()
    for rid, text in RECIPES.items():
        (rdir / f"{rid}.yaml").write_text(text)
    return {
        "RECIPES_DIR": str(rdir),
        "DATA_DIR": "/data",
        "COUCHDOGS_MEM_BUDGET": "8g",
        "RENDER_NODE": "/dev/dri/renderD128",
        "SHELL_MEM_LIMIT": "2g",
        "SCREEN_IDLE_MINUTES": "30",
        "SCREENS_DIR": str(tmp_path / "screens"),
        "STATE_DIR": str(tmp_path / "state"),
        # The compose network a device shell's page reaches the runner on.
        # In compose it is found on the runner's own container (see below).
        "COUCHDOGS_NETWORK": "couchdogs_default",
        "IMAGE_PREFIX": "",
        "IMAGE_TAG": "local",
    }


@pytest.fixture
def docker(env):
    return Docker(Path(env["SCREENS_DIR"]))


def Screens0(*args, **kwargs):
    """Screens with ask ids counting from 1, so a test can name them. The real
    start is random (see test_ask_ids_start_somewhere_new_after_a_restart)."""
    return screens_mod.Screens(*args, ask_base=0, **kwargs)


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
    return Screens0(env, docker, padd, clock=clock, sleep=clock.sleep,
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


def test_a_running_screen_on_an_old_image_is_kept(screens, docker):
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
    }
    assert shell["Labels"]["couchdogs.screen"] == DEVICE


def test_screen_and_shell_bodies_have_no_stack_binds(env, docker, padd, clock):
    # entry.sh and the shell's code live in the images, not in COUCHDOGS_DIR.
    assert "COUCHDOGS_DIR" not in env
    s = Screens0(env, docker, padd, clock=clock, sleep=clock.sleep, spawn=lambda fn: fn())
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
    s = Screens0(env, docker, padd, clock=clock, sleep=clock.sleep,
                            spawn=lambda fn: fn())
    s.open(DEVICE, 1280, 720, 60)
    devices = {d["PathOnHost"] for d in created(docker)[f"couchdogs-screen-{DEVICE}"]["HostConfig"]["Devices"]}
    assert devices == {"/dev/dri/renderD128", "/dev/dri/card1"}

    del env["CARD_NODE"]
    env["DRI_CARD"] = "/dev/dri/card2"
    fresh = Screens0(env, docker, padd, clock=clock, sleep=clock.sleep,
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


def test_open_screen_reuses_running(env, screens, docker, padd, clock):
    # Review Focus 4: a restarted runner (or server) finds the screen in
    # Docker by its name and labels, not in memory.
    screens.open(DEVICE, 1280, 720, 60)
    docker.add(f"couchdogs-{DEVICE}-es-de", app_labels("es-de", 1000, screen=DEVICE))
    fresh = Screens0(env, docker, padd, clock=clock, sleep=clock.sleep)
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
    s = Screens0(env, docker, padd, clock=clock, sleep=clock.sleep,
                            spawn=lambda fn: fn())
    assert s.network() == "couchdogs_default"


def test_idle_armed_for_screens_found_at_start(env, screens, docker, clock):
    # The idle timer lives in memory, so a runner restart must re-arm it for
    # every running device screen (the server does not release on a crash).
    screens.open(DEVICE, 1280, 720, 60)
    fresh = Screens0(env, docker, screens.padd, clock=clock, sleep=clock.sleep,
                                spawn=lambda fn: fn())
    fresh.reconcile()
    clock.now += 31 * 60
    fresh.reconcile()
    assert docker.containers[f"couchdogs-screen-{DEVICE}"]["state"] == "exited"


def test_open_clears_the_idle_deadline_of_a_running_screen(env, screens, docker, clock):
    # Important I1: a runner restart finds a device screen that a player is
    # streaming from and arms its idle timer. The device never calls /screens
    # again while it streams, so the server's keepalive is what keeps the
    # screen: /screens on a screen that is already running clears the deadline.
    screens.open(DEVICE, 1280, 720, 60)
    fresh = Screens0(env, docker, screens.padd, clock=clock, sleep=clock.sleep,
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
    assert docker.containers[f"couchdogs-screen-{DEVICE}"]["state"] == "exited"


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
        assert tv.launch("plex") == {"needs_stop": ["es-de"]}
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
    assert screens.source(DEVICE) == {"screen": DEVICE, "pipewire": f"{SOCKET}/{DEVICE}/run/pipewire-0"}
    state = screens.join(DEVICE, "tv")
    assert state["joined"] == "tv"
    assert screens.source(DEVICE) == {"screen": "tv", "pipewire": TV_PIPEWIRE}
    # padd hears the whole map, so a padd restart converges on the next send.
    assert joins_sent(padd)[-1] == {DEVICE: "tv"}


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


def test_release_of_the_device_the_tv_shows_brings_the_tv_home(screens, tv, docker, padd):
    # Nobody drives a released screen: a TV left on it shows a still picture.
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.tv_join(DEVICE)
    screens.release(DEVICE)
    assert tv.watching() is None and tv.front() is None
    assert joins_sent(padd)[-1] == {}
    assert ("couchdogs-screen-tv-1", "Handheld left", "4") in toasts(docker)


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
        200, {"screen": DEVICE, "pipewire": f"{SOCKET}/{DEVICE}/run/pipewire-0"})
    code, state = request(server + f"/screens/{DEVICE}/join", "POST", {"screen": "tv"})
    assert code == 200 and state["joined"] == "tv"
    assert request(server + f"/screens/{DEVICE}/source") == (200, {"screen": "tv", "pipewire": TV_PIPEWIRE})
    assert request(server + f"/screens/{DEVICE}/home")[1]["joined"] == "tv"
    assert request(server + f"/screens/{DEVICE}/join", "POST", {"screen": "kitchen"}) == (
        400, {"error": "unknown screen: 'kitchen'"})
    assert request(server + f"/screens/{DEVICE}/join", "POST", {})[0] == 400
    assert request(server + f"/screens/{DEVICE}/home", "POST", {})[1]["joined"] is None
    assert request(server + "/screens/d000000000001/source")[0] == 404


# --- any screen joins any other (ADR 0025) ----------------------------------

THIRD = "d000000000a11"


def test_a_device_joins_another_device(screens, docker, padd):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    state = screens.join(DEVICE, OTHER)
    assert state["joined"] == OTHER
    # The server swaps the stream to that screen's own PipeWire socket.
    assert screens.source(DEVICE) == {"screen": OTHER,
                                      "pipewire": f"{SOCKET}/{OTHER}/run/pipewire-0"}
    assert joins_sent(padd)[-1] == {DEVICE: OTHER}
    # The players on that screen are told who came in.
    assert toasts(docker) == [(f"couchdogs-screen-{OTHER}", "Handheld joined", "4")]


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
        200, {"screen": OTHER, "pipewire": f"{SOCKET}/{OTHER}/run/pipewire-0"})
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


def test_members_of_a_device_screen_are_those_who_joined_it(screens):
    screens.open(DEVICE, 1280, 720, 60)
    screens.open(OTHER, 1280, 720, 60)
    screens.join(OTHER, DEVICE)
    assert screens.members(DEVICE) == [OTHER]
    assert screens.controller(DEVICE) == DEVICE  # the starter still has its screen
    assert [m["title"] for m in screens.home(DEVICE)["members"]] == ["Device beef"]
    screens.tv_join(DEVICE)
    assert screens.members(DEVICE) == [OTHER, "tv"]
    screens.release(DEVICE)  # the starter gone: the first member controls it
    assert screens.controller(DEVICE) == OTHER


def test_a_device_joined_to_a_device_may_act_on_that_screen(screens, docker):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    screens.join(OTHER, DEVICE)
    screens.runner(DEVICE).launch("plex")
    assert screens.shared(OTHER, DEVICE, "home") == {"done": "home"}
    assert screens.runner(DEVICE).front() is None
    # The person playing there hears who did it.
    assert toasts(docker)[-1] == (f"couchdogs-screen-{DEVICE}", "Phone went Home", "4")
    screens.set_shared_control("starter")
    screens.runner(DEVICE).launch("plex")
    with pytest.raises(screens_mod.SharedDenied):
        screens.shared(OTHER, DEVICE, "home")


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
    fresh = Screens0(env, docker, padd, clock=clock, sleep=clock.sleep,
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
    assert docker.containers[f"couchdogs-screen-{DEVICE}"]["state"] == "exited"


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


def test_a_reused_screen_keeps_its_first_name(screens, docker):
    screens.open(DEVICE, 1280, 720, 60, name="First")
    screens.open(DEVICE, 1280, 720, 60, name="Second")
    assert docker.containers[f"couchdogs-screen-{DEVICE}"]["labels"]["couchdogs.name"] == "First"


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


# --- Shared screens (M6c3): members, controller, toasts, the setting -------

def toasts(docker):
    return [(n, c[2], c[3]) for n, c in docker.execs if c[:2] == ["couchdogs-overlay", "toast"]]


def test_members_of_the_tv_in_join_order(screens):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    assert screens.members("tv") == []
    screens.join(OTHER, "tv")
    screens.join(DEVICE, "tv")
    assert screens.members("tv") == [OTHER, DEVICE]
    assert screens.members(DEVICE) == []
    home = screens.tv_home()
    assert [m["title"] for m in home["members"]] == ["Phone", "Handheld"]
    assert home["controller"] == "tv" and home["shared_control"] == "everyone"
    assert home["front_title"] is None and home["ask"] is None


def test_members_of_a_watched_device_is_the_tv(screens):
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    assert screens.members(DEVICE) == ["tv"]
    home = screens.home(DEVICE)
    assert home["members"] == [{"screen": "tv", "title": "The TV"}]
    assert home["controller"] == DEVICE


def test_the_starter_controls_then_the_first_member_after_its_release(screens):
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("es-de")  # an app keeps the TV on it
    screens.tv_join(DEVICE)
    assert screens.controller(DEVICE) == DEVICE
    screens.release(DEVICE)  # idle timer running: the starter is gone
    assert screens.controller(DEVICE) == "tv"
    assert screens.controller("tv") == "tv"


def test_a_join_and_a_leave_each_toast_the_shared_screen(screens, docker):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.join(DEVICE, "tv")
    assert toasts(docker) == [("couchdogs-screen-tv-1", "Handheld joined", "4")]
    screens.go_home(DEVICE)
    assert toasts(docker)[1:] == [("couchdogs-screen-tv-1", "Handheld left", "4")]


def test_the_tv_joining_a_device_toasts_that_device(screens, docker):
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    screens.tv_go_home()
    assert toasts(docker) == [(f"couchdogs-screen-{DEVICE}", "The TV joined", "4"),
                              (f"couchdogs-screen-{DEVICE}", "The TV left", "4")]


def test_toast_argv_keeps_the_text_as_one_element(screens, docker):
    screens.open(DEVICE, 1280, 720, 60, name="Bob's; rm -rf /")
    screens.join(DEVICE, "tv")
    cmd = [c for n, c in docker.execs if c[0] == "couchdogs-overlay"][0]
    assert cmd == ["couchdogs-overlay", "toast", "Bob's; rm -rf / joined", "4"]


@pytest.mark.parametrize("failure", ["raise", "nonzero"])
def test_a_failing_toast_is_logged_and_the_join_still_succeeds(screens, docker, capsys, failure):
    screens.open(DEVICE, 1280, 720, 60)
    real = docker.exec

    def exec_(name, cmd, user="root", timeout=30):
        if cmd[0] == "couchdogs-overlay":
            if failure == "raise":
                raise screens_mod.DockerError("no such container")
            return 1, "no display"
        return real(name, cmd, user, timeout)

    docker.exec = exec_
    assert screens.join(DEVICE, "tv")["joined"] == "tv"
    assert screens.source(DEVICE)["screen"] == "tv"
    assert "toast" in capsys.readouterr().err


def test_settings_over_http_are_the_tvs_only(server, screens):
    assert request(server + "/settings", "POST", {"shared_control": "starter"})[0] == 200
    code, home = request(server + "/home")
    assert home["shared_control"] == "starter"
    assert request(server + "/settings", "POST", {"shared_control": "nobody"})[0] == 400
    assert request(server + "/settings", "POST", {})[0] == 400
    assert request(server + "/home")[1]["shared_control"] == "starter"
    assert request(server + f"/screens/{DEVICE}/settings", "POST",
                   {"shared_control": "everyone"})[0] == 404
    assert screens.settings.shared_control == "starter"


def test_front_title_is_the_app_in_front(screens, tv):
    assert tv.front_title() is None
    tv.launch("es-de")
    assert tv.front_title() == "EmulationStation"
    tv.go_home()
    assert tv.front_title() is None


def test_join_entries_carry_the_front_title_and_homes_have_ask(screens, tv):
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
    assert tv_home["ask"] is None and home["ask"] is None


def test_shared_control_is_in_the_tv_home_only(screens):
    screens.open(DEVICE, 1280, 720, 60)
    assert "shared_control" in screens.tv_home()
    assert "shared_control" not in screens.home(DEVICE)


def test_all_three_values_are_storable_and_a_restart_reads_them(screens, env, tv, docker, padd, clock):
    for value in ("starter", "ask", "everyone", "ask"):
        assert screens.set_shared_control(value)["shared_control"] == value
    fresh = Screens0(env, docker, padd, clock=clock, tv=tv)
    assert fresh.settings.shared_control == "ask"


def test_a_toast_runs_on_its_own_thread(env, docker, padd, clock, tv):
    started = []
    s = Screens0(env, docker, padd, clock=clock, tv=tv, spawn=started.append)
    s.toast("tv", "hello")
    assert len(started) == 1 and toasts(docker) == []  # queued, not run
    started[0]()
    assert toasts(docker) == [("couchdogs-screen-tv-1", "hello", "4")]


# --- Shared actions, asking, busy launches (M6c3 Task 3) ---------------------

def overlay_calls(docker, kind):
    return [(n, c[2:]) for n, c in docker.execs if c[:2] == ["couchdogs-overlay", kind]]


def prompts(padd):
    return [c[1:] for c in padd.calls if c[0] == "prompt"]


@pytest.fixture
def shared(screens, tv):
    """DEVICE ("Handheld") joined the TV, which runs Plex."""
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.join(DEVICE, "tv")
    tv.launch("plex")
    return screens


@pytest.mark.parametrize("mode,member_may", [("everyone", True), ("starter", False)])
def test_a_member_quits_by_the_setting(shared, tv, mode, member_may):
    shared.set_shared_control(mode)
    if member_may:
        assert shared.shared(DEVICE, "tv", "quit") == {"done": "quit"}
        assert tv.front() is None
        assert "couchdogs-tv-plex" not in shared.docker.containers
    else:
        with pytest.raises(screens_mod.SharedDenied, match="only The TV can quit"):
            shared.shared(DEVICE, "tv", "quit")
        assert tv.front() == "plex"


def test_a_member_goes_home_by_the_setting(shared, tv):
    shared.set_shared_control("starter")
    with pytest.raises(screens_mod.SharedDenied, match="only The TV can go Home"):
        shared.shared(DEVICE, "tv", "home")
    shared.set_shared_control("everyone")
    assert shared.shared(DEVICE, "tv", "home") == {"done": "home"}
    assert tv.front() is None
    assert {a["id"]: a["running"] for a in tv.state()["apps"]}["plex"]  # Home leaves Plex running


def test_the_controller_acts_directly_under_every_setting(screens, tv, docker):
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    screens.runner(DEVICE).launch("plex")
    screens.release(DEVICE)  # the starter is gone: the TV controls its screen
    for mode in ("starter", "ask"):
        screens.set_shared_control(mode)
        screens.runner(DEVICE).launch("plex")
        assert screens.shared("tv", DEVICE, "quit") == {"done": "quit"}
        assert screens.runner(DEVICE).front() is None
    assert prompts(screens.padd) == []


def test_a_device_that_never_joined_acts_by_the_setting(screens, tv):
    # The TV has a picture and OTHER never joined it: it is offered the TV's
    # join tile, so Home and Quit on the TV work without joining first.
    screens.open(OTHER, 1280, 720, 60)
    tv.launch("plex")
    screens.set_shared_control("starter")
    with pytest.raises(screens_mod.SharedDenied, match="only The TV can quit"):
        screens.shared(OTHER, "tv", "quit")
    screens.set_shared_control("ask")
    assert screens.shared(OTHER, "tv", "quit") == {"asked": True}
    assert tv.front() == "plex"
    assert screens._ask_of(OTHER)["state"] == "waiting"
    screens.set_shared_control("everyone")
    screens._asks.clear()
    assert screens.shared(OTHER, "tv", "quit") == {"done": "quit"}
    assert tv.front() is None
    assert screens.members("tv") == []  # acting does not join


def test_the_tv_acts_on_a_device_it_has_not_joined(screens, tv):
    screens.open(DEVICE, 1280, 720, 60)
    screens.runner(DEVICE).launch("plex")
    screens.set_shared_control("everyone")
    assert screens.shared("tv", DEVICE, "quit") == {"done": "quit"}


def test_a_device_the_tv_watches_cannot_act_on_the_tv(screens, tv):
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    with pytest.raises(screens_mod.ScreenUnavailable, match="not offered"):
        screens.shared(DEVICE, "tv", "home")


def test_an_unopened_device_is_nobody(screens, tv):
    with pytest.raises(screens_mod.ScreenUnavailable):
        screens.shared(OTHER, "tv", "home")


def test_the_starter_and_strangers_are_not_members(shared):
    for who, screen in (("tv", "tv"), (OTHER, "tv"), ("tv", DEVICE), (DEVICE, DEVICE)):
        with pytest.raises(screens_mod.ScreenUnavailable):
            shared.shared(who, screen, "quit")
    with pytest.raises(screens_mod.ScreenError):
        shared.shared(DEVICE, "tv", "reboot")
    with pytest.raises(screens_mod.ScreenError):
        shared.shared("nope", "tv", "quit")


def test_quit_on_a_tv_that_watches_a_device_brings_the_tv_home(screens, tv, docker):
    screens.open(DEVICE, 1280, 720, 60)
    screens.open(OTHER, 1280, 720, 60)
    screens.tv_join(DEVICE)
    screens.join(OTHER, "tv")
    assert tv.front() == "watch"
    assert screens.shared(OTHER, "tv", "quit") == {"done": "quit"}
    assert tv.front() is None and tv.watching() is None
    assert VIEWER not in docker.containers


def test_quit_with_nothing_in_front_is_done_without_asking(screens):
    screens.open(DEVICE, 1280, 720, 60)
    screens.join(DEVICE, "tv")
    screens.set_shared_control("ask")
    assert screens.shared(DEVICE, "tv", "quit") == {"done": "quit"}
    assert prompts(screens.padd) == []


def ask_quit(shared):
    shared.set_shared_control("ask")
    return shared.shared(DEVICE, "tv", "quit")


def test_an_ask_puts_a_prompt_on_the_screen_and_on_padd(shared, docker, padd, tv):
    assert ask_quit(shared) == {"asked": True}
    assert prompts(padd) == [("tv", 1)]
    assert overlay_calls(docker, "prompt") == [("couchdogs-screen-tv-1", ["Handheld wants to quit Plex", "20"])]
    assert tv.front() == "plex"  # nothing happens until the starter answers


def test_the_home_prompt_has_its_own_words(shared, docker):
    shared.set_shared_control("ask")
    shared.shared(DEVICE, "tv", "home")
    assert overlay_calls(docker, "prompt")[0][1][0] == "Handheld wants to go Home"


def test_yes_runs_the_action_and_takes_the_prompt_down(shared, docker, padd, tv):
    ask_quit(shared)
    assert shared.answer("tv", 1, True) is None
    assert tv.front() is None
    assert prompts(padd) == [("tv", 1), ("tv", None)]
    assert overlay_calls(docker, "clear") == [("couchdogs-screen-tv-1", [])]
    assert shared.home(DEVICE)["ask"] == {"screen": "tv", "action": "quit", "state": "allowed"}


def test_no_refuses_and_takes_the_prompt_down(shared, docker, padd, tv):
    ask_quit(shared)
    shared.answer("tv", 1, False)
    assert tv.front() == "plex"
    assert prompts(padd)[-1] == ("tv", None) and len(overlay_calls(docker, "clear")) == 1
    assert shared.home(DEVICE)["ask"]["state"] == "refused"


def test_twenty_seconds_refuse_on_the_reconcile_pass(shared, docker, padd, tv, clock):
    ask_quit(shared)
    clock.now += 19
    shared.reconcile()
    assert shared.home(DEVICE)["ask"]["state"] == "waiting"
    clock.now += 2
    shared.reconcile()
    assert tv.front() == "plex"
    assert shared.home(DEVICE)["ask"]["state"] == "refused"
    assert prompts(padd)[-1] == ("tv", None) and len(overlay_calls(docker, "clear")) == 1
    # A late answer to the old prompt changes nothing.
    shared.answer("tv", 1, True)
    assert tv.front() == "plex"


def test_the_members_ask_field_lasts_ten_seconds_after_the_outcome(shared, clock):
    assert shared.home(DEVICE)["ask"] is None
    ask_quit(shared)
    assert shared.home(DEVICE)["ask"] == {"screen": "tv", "action": "quit", "state": "waiting"}
    shared.answer("tv", 1, False)
    clock.now += 9
    assert shared.home(DEVICE)["ask"]["state"] == "refused"
    clock.now += 2
    assert shared.home(DEVICE)["ask"] is None
    shared.reconcile()
    assert shared._asks == {}
    # The TV's own home never shows a member's ask.
    assert shared.tv_home()["ask"] is None


def test_a_second_ask_while_one_is_up_is_409_and_one_prompt(shared, docker, padd):
    shared.open(OTHER, 1280, 720, 60, name="Phone")
    shared.join(OTHER, "tv")
    ask_quit(shared)
    with pytest.raises(screens_mod.ScreenUnavailable, match="already asking"):
        shared.shared(OTHER, "tv", "home")
    with pytest.raises(screens_mod.ScreenUnavailable, match="already asking"):
        shared.shared(DEVICE, "tv", "quit")
    assert prompts(padd) == [("tv", 1)] and len(overlay_calls(docker, "prompt")) == 1
    assert shared.home(OTHER)["ask"] is None
    # After the answer a new ask is fine, with a new id.
    shared.answer("tv", 1, False)
    assert shared.shared(OTHER, "tv", "home") == {"asked": True}
    assert prompts(padd)[-1] == ("tv", 2)


def test_two_asks_at_once_make_one_prompt(shared, docker, padd):
    shared.open(OTHER, 1280, 720, 60)
    shared.join(OTHER, "tv")
    shared.set_shared_control("ask")
    results = []
    gate = threading.Barrier(2)

    def go(member):
        gate.wait()
        try:
            results.append(shared.shared(member, "tv", "home"))
        except screens_mod.ScreenUnavailable as e:
            results.append(str(e))

    threads = [threading.Thread(target=go, args=(m,)) for m in (DEVICE, OTHER)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(1 for r in results if r == {"asked": True}) == 1
    assert len(overlay_calls(docker, "prompt")) == 1


def test_stale_or_wrong_answers_are_ignored(shared, padd, tv):
    ask_quit(shared)
    for bad in (7, 0, None, "1", True, 1.0, -1):
        shared.answer("tv", bad, True)
    shared.answer(DEVICE, 1, True)  # another screen's
    assert tv.front() == "plex" and shared.home(DEVICE)["ask"]["state"] == "waiting"
    shared.answer("tv", 1, True)
    assert tv.front() is None
    shared.answer("tv", 1, False)  # answered already: nothing again
    assert shared.home(DEVICE)["ask"]["state"] == "allowed"


def test_the_starter_released_during_an_ask_runs_the_action_and_clears_the_prompt(
        screens, docker, padd, tv):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.tv_join(DEVICE)
    screens.runner(DEVICE).launch("plex")
    screens.set_shared_control("ask")
    assert screens.shared("tv", DEVICE, "quit") == {"asked": True}
    assert prompts(padd) == [(DEVICE, 1)]
    assert overlay_calls(docker, "prompt")[0][0] == f"couchdogs-screen-{DEVICE}"
    screens.release(DEVICE)
    # The TV controls that screen now: its action ran with no prompt left up.
    assert screens.runner(DEVICE).front() is None
    assert prompts(padd)[-1] == (DEVICE, None)
    assert overlay_calls(docker, "clear") == [(f"couchdogs-screen-{DEVICE}", [])]
    assert screens.tv_home()["ask"]["state"] == "allowed"


def test_the_asker_leaving_takes_its_prompt_down(shared, padd, docker):
    ask_quit(shared)
    shared.go_home(DEVICE)
    assert prompts(padd)[-1] == ("tv", None)
    assert shared.home(DEVICE)["ask"] is None


def test_a_prompt_that_comes_up_late_is_not_shown_after_its_clear(env, docker, padd, clock, tv):
    queued = []
    s = Screens0(env, docker, padd, clock=clock, tv=tv, spawn=queued.append)
    s._joins[DEVICE] = "tv"
    s._runners[DEVICE] = object()
    s._present = lambda d: True
    tv.launch("plex")
    s.set_shared_control("ask")
    s.shared(DEVICE, "tv", "quit")
    s.answer("tv", 1, False)  # answered before the prompt thread ran
    for fn in queued:
        fn()
    assert overlay_calls(docker, "prompt") == [] and prompts(padd)[-1] == ("tv", None)


def test_a_failing_padd_prompt_never_changes_the_outcome(shared, padd, tv, capsys):
    def boom(screen, ident):
        raise OSError("padd down")
    padd.prompt = boom
    shared.set_shared_control("starter")
    with pytest.raises(screens_mod.SharedDenied):
        shared.shared(DEVICE, "tv", "quit")
    shared.set_shared_control("ask")
    assert shared.shared(DEVICE, "tv", "quit") == {"asked": True}
    shared.answer("tv", 1, True)
    assert tv.front() is None
    assert "prompt" in capsys.readouterr().err


@pytest.mark.parametrize("what", ["raise", "nonzero"])
def test_a_prompt_that_cannot_be_shown_is_refused_and_padd_never_armed(shared, docker, padd, tv, capsys, what):
    # I1: padd takes the starter's A and B only for a question that is on
    # screen. If the overlay failed, arming padd would let the next in-game A
    # answer "yes" to a question nobody saw.
    real = docker.exec

    def exec_(name, cmd, user="root", timeout=30):
        if cmd[:2] == ["couchdogs-overlay", "prompt"]:
            if what == "raise":
                raise screens_mod.DockerError("no such container")
            return 1, "no display"
        return real(name, cmd, user, timeout)

    docker.exec = exec_
    shared.set_shared_control("ask")
    assert shared.shared(DEVICE, "tv", "quit") == {"asked": True}  # never a 500
    assert ("tv", 1) not in prompts(padd)
    assert prompts(padd)[-1] == ("tv", None)  # and nothing is left armed
    assert shared._ask_of(DEVICE)["state"] == "refused"
    assert tv.front() == "plex"  # refused: nothing was quit
    assert "could not show the question" in capsys.readouterr().err


def test_a_toast_never_replaces_a_prompt_that_is_up(shared, docker):
    shared.set_shared_control("ask")
    shared.shared(DEVICE, "tv", "quit")
    before = len(toasts(docker))
    shared.toast("tv", "Phone joined")  # would kill the prompt window
    assert len(toasts(docker)) == before
    shared.answer("tv", 1, False)
    shared.toast("tv", "Phone left")
    assert toasts(docker)[-1][1] == "Phone left"


def test_a_failing_action_after_yes_is_logged(shared, tv, capsys, monkeypatch):
    ask_quit(shared)
    monkeypatch.setattr(tv, "stop", lambda app: (_ for _ in ()).throw(runner_mod.RunnerError("stuck")))
    shared.answer("tv", 1, True)
    assert "stuck" in capsys.readouterr().err


def test_a_front_that_changed_before_yes_is_left_alone(shared, tv):
    ask_quit(shared)
    tv.stop("plex")
    tv.launch("es-de")
    shared.answer("tv", 1, True)
    assert tv.front() == "es-de"


# --- over HTTP ---------------------------------------------------------------

def test_shared_over_http(server, shared, tv):
    assert request(server + "/shared", "POST", {"screen": "tv", "action": "quit"})[0] == 409  # the TV is no member of itself
    assert request(server + f"/screens/{DEVICE}/shared", "POST", {"screen": "tv", "action": "x"})[0] == 400
    assert request(server + f"/screens/{DEVICE}/shared", "POST", {"screen": "tv"})[0] == 400
    shared.set_shared_control("starter")
    code, body = request(server + f"/screens/{DEVICE}/shared", "POST", {"screen": "tv", "action": "quit"})
    assert code == 403 and "The TV" in body["error"]
    shared.set_shared_control("ask")
    code, body = request(server + f"/screens/{DEVICE}/shared", "POST", {"screen": "tv", "action": "quit"})
    assert (code, body) == (202, {"asked": True})
    assert request(server + f"/screens/{DEVICE}/shared", "POST", {"screen": "tv", "action": "home"})[0] == 409
    assert request(server + f"/screens/{DEVICE}/home")[1]["ask"]["state"] == "waiting"
    assert request(server + "/answer", "POST", {"screen": "tv", "id": 99, "yes": True}) == (200, {})
    assert tv.front() == "plex"
    assert request(server + "/answer", "POST", {"screen": "tv", "id": 1}) [0] == 400
    assert request(server + "/answer", "POST", {"screen": "tv", "id": 1, "yes": True}) == (200, {})
    assert tv.front() is None
    shared.set_shared_control("everyone")
    assert request(server + f"/screens/{DEVICE}/shared", "POST", {"screen": "tv", "action": "home"})[0] == 200
    assert request(server + f"/screens/{OTHER}/shared", "POST", {"screen": "tv", "action": "home"})[0] == 409  # never opened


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
    (Path(env["RECIPES_DIR"]) / "calc.yaml").write_text(
        "id: calc\ntitle: Calc\nimage: couchdogs-es-de:local\nmem_limit: 1g\ncopies: many\n")
    screens.open(DEVICE, 1280, 720, 60)
    tv.launch("calc")
    code, body = request(server + f"/screens/{DEVICE}/launch", "POST", {"app_id": "calc"})
    assert code == 409
    assert body["busy"] == {"screen": "tv", "title": "Calc", "join": True, "own": True}
    code, body = request(server + f"/screens/{DEVICE}/launch", "POST", {"app_id": "calc", "own": True})
    assert (code, body) == (200, {"started": "calc"})


# --- prompt clears are tied to their ask (fix round 1) ----------------------

@pytest.fixture
def queued(env, docker, padd, clock, tv):
    """Screens whose spawned jobs wait in a list the test runs in any order."""
    jobs = []
    s = Screens0(env, docker, padd, clock=clock, tv=tv, spawn=jobs.append)
    s._joins[DEVICE] = "tv"
    s._joins[OTHER] = "tv"
    s._present = lambda d: True
    tv.launch("plex")
    s.set_shared_control("ask")
    s.jobs = jobs
    return s


def test_a_dropped_ask_whose_up_runs_after_its_clear_shows_nothing(queued, docker, padd):
    queued.shared(DEVICE, "tv", "quit")
    queued._drop_asks_by(DEVICE)  # the member left at once
    up, clear = queued.jobs
    clear()
    up()
    assert overlay_calls(docker, "prompt") == []
    assert [c for c in prompts(padd)] == [("tv", None)]


def test_an_old_clear_does_not_take_down_a_newer_prompt(queued, docker, padd):
    queued.shared(DEVICE, "tv", "quit")
    queued.answer("tv", 1, False)
    queued.shared(OTHER, "tv", "home")  # ask 2 is waiting now
    up1, clear1, up2 = queued.jobs
    up1()
    up2()
    clear1()  # stale: ask 2 owns the prompt
    assert overlay_calls(docker, "clear") == []
    assert prompts(padd)[-1] == ("tv", 2)
    assert [c[1][0] for c in overlay_calls(docker, "prompt")] == ["Device beef wants to go Home"]


def test_the_clear_of_the_last_ask_still_runs(queued, docker, padd):
    queued.shared(DEVICE, "tv", "quit")
    queued.answer("tv", 1, False)
    for job in list(queued.jobs):
        job()
    assert prompts(padd)[-1] == ("tv", None) and len(overlay_calls(docker, "clear")) == 1


def test_the_quit_prompt_for_a_watched_device_names_it(screens, docker):
    screens.open(DEVICE, 1280, 720, 60, name="Cam")
    screens.open(OTHER, 1280, 720, 60, name="Phone")
    screens.tv_join(DEVICE)
    screens.join(OTHER, "tv")
    screens.set_shared_control("ask")
    screens.shared(OTHER, "tv", "quit")
    assert overlay_calls(docker, "prompt")[0][1][0] == "Phone wants to stop watching Cam"


def test_home_on_a_screen_already_home_is_done_without_asking(screens, padd):
    screens.open(DEVICE, 1280, 720, 60)
    screens.join(DEVICE, "tv")
    screens.set_shared_control("ask")
    assert screens.shared(DEVICE, "tv", "home") == {"done": "home"}
    assert prompts(padd) == []


def test_busy_join_is_false_where_the_join_would_be_refused(screens, tv):
    screens.open(DEVICE, 1280, 720, 60)
    screens.join(DEVICE, "tv")
    assert screens._join_ok("tv", DEVICE) is False  # it shows the TV
    screens.go_home(DEVICE)
    screens.tv_join(DEVICE)
    assert screens._join_ok(DEVICE, "tv") is False  # the TV shows it


# --- final review fixes ------------------------------------------------------

def test_ask_ids_start_somewhere_new_after_a_restart(env, docker, padd, clock, tv):
    # I2: padd keeps "same id again changes nothing", so a restarted runner
    # counting from 1 again could reuse the id of a prompt padd still holds.
    a = screens_mod.Screens(env, docker, padd, clock=clock, tv=tv)
    b = screens_mod.Screens(env, docker, padd, clock=clock, tv=tv)
    assert a._ask_seq != b._ask_seq and a._ask_seq > 0 and b._ask_seq > 0


@pytest.mark.parametrize("action,text", [("quit", "Handheld quit Plex"), ("home", "Handheld went Home")])
def test_a_shared_action_by_someone_else_is_toasted_on_that_screen(shared, docker, action, text):
    # I4: the gate lets any offered device act; the players on that screen are
    # told who did it.
    assert shared.shared(DEVICE, "tv", action) == {"done": action}
    assert toasts(docker)[-1] == ("couchdogs-screen-tv-1", text, "4")


def test_the_controller_acting_toasts_nothing(screens, docker):
    screens.open(DEVICE, 1280, 720, 60)
    screens.tv_join(DEVICE)
    screens.runner(DEVICE).launch("plex")
    screens.release(DEVICE)  # the TV controls the device's screen now
    before = len(toasts(docker))
    assert screens.shared("tv", DEVICE, "quit") == {"done": "quit"}
    assert len(toasts(docker)) == before


def test_quitting_with_nothing_running_toasts_nothing(screens, docker, tv):
    screens.open(DEVICE, 1280, 720, 60, name="Handheld")
    screens.join(DEVICE, "tv")
    before = len(toasts(docker))
    screens.shared(DEVICE, "tv", "quit")
    assert len(toasts(docker)) == before


# --- NVIDIA (ADR 0023) -----------------------------------------------------------

NVIDIA_REQUEST = [{"Driver": "nvidia", "Count": -1,
                   "Capabilities": [["gpu", "graphics", "display", "video", "compute", "utility"]]}]


def test_nvidia_device_screen_and_shell_ask_the_toolkit_for_the_gpu(env, docker, padd, clock, tv):
    env["GPU_VENDOR"] = "nvidia"
    nvidia = Screens0(env, docker, padd, clock=clock, sleep=clock.sleep, spawn=lambda fn: fn(),
                      budget_lock=tv._budget_lock, tv=tv)
    nvidia.open(DEVICE, 1280, 720, 60)
    bodies = created(docker)
    assert bodies[f"couchdogs-screen-{DEVICE}"]["HostConfig"]["DeviceRequests"] == NVIDIA_REQUEST
    assert bodies[f"couchdogs-{DEVICE}-shell"]["HostConfig"]["DeviceRequests"] == NVIDIA_REQUEST


@pytest.mark.parametrize("vendor", [None, "", "amd", "intel"])
def test_other_vendors_leave_the_screen_and_shell_bodies_alone(env, docker, padd, clock, tv, vendor):
    if vendor is not None:
        env["GPU_VENDOR"] = vendor
    plain = Screens0(env, docker, padd, clock=clock, sleep=clock.sleep, spawn=lambda fn: fn(),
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
    assert docker.containers[f"couchdogs-screen-{OTHER}"]["state"] == "exited"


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
    first = Screens0(env, docker, padd, clock=clock, sleep=clock.sleep,
                     spawn=lambda fn: fn(), budget_lock=tv._budget_lock, tv=tv)
    first.open(DEVICE, 1280, 720, 60)
    first.open(OTHER, 1280, 720, 60)
    clock.now += 60 * 60  # both still connected when the runner restarts
    again = Screens0(env, docker, padd, clock=clock, sleep=clock.sleep,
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
