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
        self.networks = {}  # container name -> NetworkSettings.Networks
        self.no_picture = set()  # containers whose PipeWire has no Gamescope node

    def inspect(self, name):
        info = super().inspect(name)
        if info is not None and name in self.networks:
            info["NetworkSettings"] = {"Networks": self.networks[name]}
        return info

    def exec(self, name, cmd, user="root", timeout=30):
        self.execs.append((name, list(cmd)))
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
        "COUCHDOGS_DATA": "/srv/couchdogs/data",
        "COUCHDOGS_DIR": "/srv/couchdogs/stack",
        "COUCHDOGS_MEM_BUDGET": "8g",
        "RENDER_NODE": "/dev/dri/renderD128",
        "SHELL_MEM_LIMIT": "2g",
        "SCREEN_IDLE_MINUTES": "30",
        "SCREENS_DIR": str(tmp_path / "screens"),
        # The compose network a device shell's page reaches the runner on.
        # In compose it is found on the runner's own container (see below).
        "COUCHDOGS_NETWORK": "couchdogs_default",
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
    # Stops run inline here, so a test can assert the result of a reconcile;
    # production runs each idle stop on its own thread (screens.reconcile).
    return screens_mod.Screens(env, docker, padd, clock=clock, sleep=clock.sleep,
                               spawn=lambda fn: fn())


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
    assert docker.containers[f"couchdogs-screen-{DEVICE}"]["state"] == "exited"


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
    assert home["join"] == [{"screen": "tv", "title": "TV"}]
    assert home["joined"] is None
    assert "apps" in home
    assert "join" not in tv.state() and "joined" not in tv.state()


def test_only_the_tv_can_be_joined(screens):
    screens.open(DEVICE, 1280, 720, 60)
    with pytest.raises(screens_mod.ScreenError, match="unknown screen"):
        screens.join(DEVICE, "d000000000001")
    with pytest.raises(screens_mod.ScreenError, match="unknown screen"):
        screens.join(DEVICE, DEVICE)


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


TV_SCREEN = "couchdogs-screen-tv-1"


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
    assert screens.home(DEVICE)["join"] == [{"screen": "tv", "title": "TV"}]
    assert screens.join(DEVICE, "tv")["joined"] == "tv"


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
