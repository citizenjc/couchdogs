import json
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import write_store

import api
import install
import oci
import runner as runner_mod
import screens as screens_mod
from test_runner import FakeDocker, FakePadd, FakeScreen, fake_installer

TOKEN = "t0ken-for-tests-0123456789"


class FakeRunner:
    """Records calls; answers like runner.Runner."""

    def __init__(self):
        self.calls = []
        self.screen = FakeScreen()
        self._front = None
        self.launch_reply = {"started": "es-de"}
        self.fail = None  # RunnerError message for launch/stop
        self.busy = None  # RunnerBusy detail for launch
        self.reconcile_error = None
        self.store_reply = {"apps": [{"id": "plex", "title": "Plex", "state": "install"}]}
        self.install_error = None  # install.InstallError to raise
        self.remove_error = None  # runner.StoreBusy to raise
        self.tv_present = True  # TV=on (ADR 0032): the bare paths are the TV's

    def state(self):
        return {"apps": [{"id": "es-de", "title": "EmulationStation", "icon": "",
                          "running": self._front == "es-de", "front": self._front == "es-de"},
                         {"id": "plex", "title": "Plex", "icon": "", "running": True, "front": False}],
                "errors": ["broken.yaml: no image"]}

    def front(self):
        return self._front

    def go_home(self):
        self.calls.append(("go_home",))
        self._front = None
        return self.state()

    def launch(self, app_id, confirm_stop=False, own=False):
        self.calls.append(("launch", app_id, confirm_stop) + (("own",) if own else ()))
        if self.busy:
            raise runner_mod.RunnerBusy("Plex is already running on screen 'tv'", self.busy)
        if self.fail:
            raise runner_mod.RunnerError(self.fail)
        return self.launch_reply

    def stop(self, app_id):
        self.calls.append(("stop", app_id))
        if self.fail:
            raise runner_mod.RunnerError(self.fail)
        if self._front == app_id:
            self._front = None
        return self.state()

    def store(self):
        self.calls.append(("store",))
        return self.store_reply

    def install(self, app_id):
        self.calls.append(("install", app_id))
        if self.install_error:
            raise self.install_error
        return {"queued": app_id}

    def remove_app(self, app_id):
        self.calls.append(("remove_app", app_id))
        if self.remove_error:
            raise self.remove_error
        return {"removed": app_id}

    def reconcile(self):
        self.calls.append(("reconcile",))
        if self.reconcile_error:
            raise self.reconcile_error


class RestartDocker:
    def __init__(self):
        self.restarts = []

    def restart(self, name, timeout=15):
        self.restarts.append(name)


def request(url, method="GET", body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def serve(srv):
    # A short poll so shutdown() in teardown does not wait half a second.
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}"


def wait_until(check, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


@pytest.fixture
def fake():
    return FakeRunner()


class FakeScreens:
    """The TV's side of screens.Screens, on top of a FakeRunner."""

    def __init__(self, tv):
        self.tv = tv

    def tv_home(self):
        return {**self.tv.state(), "join": [], "joined": None}

    def tv_go_home(self):
        self.tv.go_home()
        return self.tv_home()

    def set_local(self, pads, keys):
        self.tv.calls.append(("set_local", pads, keys))
        return {}

    def set_inputs(self, pads, keys, screens):
        self.tv.calls.append(("set_inputs", pads, keys, screens))
        return {}

    # The one launch path the bare /launch uses, so the screen's Controls hint
    # could follow it (ADR 0033); the fake screen has no settings for it.
    def launch(self, screen, app_id, confirm_stop=False, own=False):
        assert screen == "tv"
        return self.tv.launch(app_id, confirm_stop=confirm_stop, own=own)

    def notify(self, screen, body):
        self.tv.calls.append(("notify", screen, body))
        return True

    def volume(self, change):
        self.tv.calls.append(("volume", change))
        if change not in ("up", "down", "mute"):
            raise screens_mod.ScreenError("expected up, down or mute")
        return {"volume": 55, "muted": False}

    # The store's device paths: the household's store, whoever asks.
    def store(self, device):
        self.tv.calls.append(("device_store", device))
        return self.tv.store()

    def install(self, device, app_id):
        self.tv.calls.append(("device_install", device, app_id))
        return self.tv.install(app_id)

    def remove_app(self, device, app_id):
        self.tv.calls.append(("device_remove", device, app_id))
        return self.tv.remove_app(app_id)

    # The household's device paths: the same household, from any home.
    def household(self, device):
        screens_mod._check(device)
        return self.tv

    # Signing out every browser is the household's, and the screens tell the
    # other homes (None: the LAN page, which is no screen).
    def signout(self, device=None):
        if device not in (None, "tv"):
            screens_mod._check(device)
        self.tv.household_signout()
        return {}


@pytest.fixture
def internal(fake):
    srv = api.make_api(fake, "127.0.0.1", 0, FakeScreens(fake))
    yield serve(srv)
    srv.shutdown()
    srv.server_close()


def control_env(**kw):
    return {"TV_CONTROL_TOKEN": TOKEN, "TV_CONTROL_BIND": "127.0.0.1", "TV_CONTROL_PORT": "0", **kw}


@pytest.fixture
def docker():
    return RestartDocker()


@pytest.fixture
def control(fake, docker):
    srv = api.make_control(fake, docker, control_env())
    yield serve(srv)
    srv.shutdown()
    srv.server_close()


# --- internal API (the shell) ------------------------------------------------

def test_home_is_state(internal, fake):
    assert request(internal + "/home") == (200, {**fake.state(), "join": [], "joined": None})
    assert fake.calls == []  # polled by the page: no side effects


def test_post_home_goes_home(internal, fake):
    fake._front = "es-de"
    status, body = request(internal + "/home", "POST", {})
    assert status == 200 and fake.calls == [("go_home",)]
    assert body["apps"][0]["front"] is False


def test_launch_passes_confirm_stop(internal, fake):
    assert request(internal + "/launch", "POST", {"app_id": "es-de"}) == (200, {"started": "es-de"})
    fake.launch_reply = {"needs_stop": ["plex"]}
    assert request(internal + "/launch", "POST", {"app_id": "es-de"}) == (200, {"needs_stop": ["plex"]})
    request(internal + "/launch", "POST", {"app_id": "es-de", "confirm_stop": True})
    assert fake.calls == [("launch", "es-de", False), ("launch", "es-de", False), ("launch", "es-de", True)]


def test_launch_runner_error_is_400(internal, fake):
    fake.fail = "Big needs 10 GB, budget is 8 GB (COUCHDOGS_MEM_BUDGET)"
    assert request(internal + "/launch", "POST", {"app_id": "big"}) == (400, {"error": fake.fail})


def test_stop(internal, fake):
    fake._front = "es-de"
    status, body = request(internal + "/stop", "POST", {"app_id": "es-de"})
    assert status == 200 and fake.calls == [("stop", "es-de")] and "apps" in body


def test_bad_body_is_400(internal, fake):
    for body in ("not an object", {"id": "es-de"}, ["es-de"]):
        status, reply = request(internal + "/launch", "POST", body)
        assert status == 400 and "app_id" in reply["error"], body
    assert fake.calls == []


def test_unexpected_error_is_500(internal, fake, capsys):
    fake.launch = lambda *a, **kw: {}["boom"]
    status, body = request(internal + "/launch", "POST", {"app_id": "es-de"})
    assert status == 500 and "internal error" in body["error"]


def test_unknown_path_is_404(internal):
    assert request(internal + "/nope")[0] == 404
    assert request(internal + "/restart", "POST", {})[0] == 404  # control only, behind the token


def test_internal_api_with_the_real_runner(tmp_path):
    env = {"DATA_DIR": "/srv/d", "COUCHDOGS_MEM_BUDGET": "8g",
           "STATE_DIR": str(tmp_path / "state")}
    write_store(env, {"es-de": "id: es-de\ntitle: EmulationStation\n"
                              "image: couchdogs-es-de:local\nmem_limit: 6g\ncopies: one\n"})
    run = runner_mod.Runner(env, FakeDocker(), FakeScreen(), FakePadd())
    srv = api.make_api(run, "127.0.0.1", 0)
    url = serve(srv)
    try:
        assert request(url + "/launch", "POST", {"app_id": "es-de"}) == (200, {"started": "es-de"})
        status, home = request(url + "/home")
        assert home["apps"][0]["front"] is True
        status, reply = request(url + "/launch", "POST", {"app_id": "nope"})
        assert status == 400 and "no app" in reply["error"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_get_voice_and_post_settings_voice_languages(tmp_path):
    # Remote voice typing (Task 6): the voice service reads the household's
    # codes from the runner, and the page sets them like the clock.
    env = {"DATA_DIR": "/srv/d", "COUCHDOGS_MEM_BUDGET": "8g",
           "STATE_DIR": str(tmp_path / "state")}
    write_store(env, {"es-de": "id: es-de\ntitle: EmulationStation\n"
                              "image: couchdogs-es-de:local\nmem_limit: 6g\ncopies: one\n"})
    run = runner_mod.Runner(env, FakeDocker(), FakeScreen(), FakePadd())
    srv = api.make_api(run, "127.0.0.1", 0)
    url = serve(srv)
    try:
        assert request(url + "/voice") == (200, {"languages": []})
        assert request(url + "/settings", "POST", {"voice_languages": ["pt"]})[0] == 200
        assert request(url + "/voice") == (200, {"languages": ["pt"]})
        assert request(url + "/settings", "POST", {"voice_languages": ["zz"]})[0] == 400
        assert request(url + "/voice") == (200, {"languages": ["pt"]})
        # The page's own limit: five pass, a sixth is refused and writes nothing.
        five = ["en", "pt", "es", "fr", "de"]
        assert request(url + "/settings", "POST", {"voice_languages": five})[0] == 200
        assert request(url + "/voice") == (200, {"languages": five})
        assert request(url + "/settings", "POST",
                       {"voice_languages": five + ["it"]})[0] == 400
        assert request(url + "/voice") == (200, {"languages": five})
        # The voice service's report of a mic remote reaches every home.
        assert request(url + "/home")[1]["settings"]["voice_remote"] is False
        assert request(url + "/voice", "POST", {}) == (200, {"voice_remote": True})
        assert request(url + "/home")[1]["settings"]["voice_remote"] is True
    finally:
        srv.shutdown()
        srv.server_close()


# --- the store (M7a) ---------------------------------------------------------
def test_store_is_the_catalogue(internal, fake):
    assert request(internal + "/store") == (200, fake.store_reply)
    assert fake.calls == [("store",)]


def test_install_is_accepted(internal, fake):
    assert request(internal + "/store/install", "POST", {"app_id": "plex"}) == (202, {"queued": "plex"})
    assert fake.calls == [("install", "plex")]


def test_install_error_keeps_its_status(internal, fake):
    # The installer says why with a status the caller can act on: 507 for no
    # disk space, 400 for a recipe that cannot build.
    fake.install_error = install.InstallError(
        "not enough disk space: Plex needs about 2 GB, 1 GB free", 507)
    assert request(internal + "/store/install", "POST", {"app_id": "plex"}) == (
        507, {"error": "not enough disk space: Plex needs about 2 GB, 1 GB free"})
    fake.install_error = install.InstallError("plex: build folder 'plex' is missing", 400)
    assert request(internal + "/store/install", "POST", {"app_id": "plex"}) == (
        400, {"error": "plex: build folder 'plex' is missing"})


def test_remove(internal, fake):
    assert request(internal + "/store/remove", "POST", {"app_id": "plex"}) == (200, {"removed": "plex"})
    assert fake.calls == [("remove_app", "plex")]


def test_remove_while_it_runs_or_installs_is_409(internal, fake):
    fake.remove_error = runner_mod.StoreBusy("Plex is running on screen 'den': close it first")
    assert request(internal + "/store/remove", "POST", {"app_id": "plex"}) == (
        409, {"error": "Plex is running on screen 'den': close it first"})


def test_a_bad_store_body_is_400(internal, fake):
    for path in ("/store/install", "/store/remove"):
        for body in ({"id": "plex"}, {"app_id": ""}, {"app_id": True}, "nope"):
            status, reply = request(internal + path, "POST", body)
            assert status == 400 and "app_id" in reply["error"], (path, body)
    assert fake.calls == []


def test_a_device_store_route_acts_the_same(internal, fake):
    assert request(internal + "/screens/d0123456789ab/store") == (200, fake.store_reply)
    assert request(internal + "/screens/d0123456789ab/store/install", "POST",
                   {"app_id": "plex"}) == (202, {"queued": "plex"})
    assert request(internal + "/screens/d0123456789ab/store/remove", "POST",
                   {"app_id": "plex"}) == (200, {"removed": "plex"})
    assert fake.calls == [("device_store", "d0123456789ab"), ("store",),
                          ("device_install", "d0123456789ab", "plex"), ("install", "plex"),
                          ("device_remove", "d0123456789ab", "plex"), ("remove_app", "plex")]


def test_a_device_store_needs_no_open_screen(tmp_path):
    # The store is the household's: a device whose screen is not running can
    # still browse and install, and every screen's runner shares one Installer
    # (an app installing on the TV cannot be removed from a device).
    images = tmp_path / "images" / "plex"
    images.mkdir(parents=True)
    (images / "Dockerfile").write_text("FROM scratch\n")
    env = {"COUCHDOGS_MEM_BUDGET": "8g",
           "IMAGES_DIR": str(tmp_path / "images"), "STATE_DIR": str(tmp_path / "state")}
    write_store(env, {"plex": "id: plex\ntitle: Plex\nimage: couchdogs-plex:local\nmem_limit: 2g\n"
                              "store: {about: Plex, kind: watch, size: 2g, build: plex}\n"})
    docker = FakeDocker()
    docker.images.discard("couchdogs-plex:local")
    run = runner_mod.Runner(env, docker, FakeScreen(), FakePadd())
    run.installer = fake_installer(env, docker)
    registry = screens_mod.Screens(env, docker, FakePadd(), tv=run)
    srv = api.make_api(run, "127.0.0.1", 0, registry)
    url = serve(srv)
    try:
        assert registry.runner("d0123456789ab").installer is run.installer
        assert request(url + "/screens/d0123456789ab/store") == (
            200, {"apps": [{"id": "plex", "title": "Plex",
                            "icon": "/api/store/icon/plex", "about": "Plex",
                            "kind": "watch", "uses": [], "size": 2 * 1024**3,
                            "measured": False, "state": "install",
                            "progress": None, "error": None}],
                  "store_error": "Store not set up"})
        assert request(url + "/screens/d0123456789ab/store/install", "POST",
                       {"app_id": "plex"}) == (202, {"queued": "plex"})
        assert run.store()["apps"][0]["state"] == "waiting"
        status, body = request(url + "/screens/nope/store")
        assert status == 400 and "not a device id" in body["error"]
    finally:
        srv.shutdown()
        srv.server_close()


# --- control API (Home Assistant) --------------------------------------------

def test_control_off_without_token(fake, docker, capsys):
    assert api.make_control(fake, docker, control_env(TV_CONTROL_TOKEN="")) is None
    assert "control: off" in capsys.readouterr().err


def test_control_off_with_short_token(fake, docker, capsys):
    assert api.make_control(fake, docker, control_env(TV_CONTROL_TOKEN="short")) is None
    assert "too short" in capsys.readouterr().err


def test_control_not_listening_without_token(fake, docker):
    # main() only serves what make_control returns: nothing bound on the port.
    port = socket.socket()
    port.bind(("127.0.0.1", 0))
    free = port.getsockname()[1]
    port.close()
    assert api.make_control(fake, docker, control_env(TV_CONTROL_TOKEN="", TV_CONTROL_PORT=str(free))) is None
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", free), timeout=0.2)


def test_control_wrong_token_is_401_and_never_logged(control, fake, docker, capsys):
    assert request(control + "/status") == (401, {"error": "unauthorized"})
    assert request(control + "/restart", "POST", {}, token="wrong" * 8) == (401, {"error": "unauthorized"})
    assert request(control + "/home", "POST", {}, token=TOKEN[:-1])[0] == 401
    assert request(control + "/status", token=TOKEN)[0] == 200
    assert fake.calls == [] and docker.restarts == []
    err = capsys.readouterr().err
    assert "control: GET /status" in err
    assert TOKEN not in err and "wrong" not in err


def test_control_status(control, fake):
    fake._front = "es-de"
    assert request(control + "/status", token=TOKEN) == (
        200, {"front": "es-de", "apps_running": ["es-de", "plex"], "screen": "up"})
    fake._front = None
    fake.screen.up = False
    assert request(control + "/status", token=TOKEN) == (
        200, {"front": None, "apps_running": ["plex"], "screen": "down"})


def test_control_restart_restarts_the_screen(control, docker):
    assert request(control + "/restart", "POST", {}, token=TOKEN) == (202, {"restarting": "couchdogs-screen-tv-1"})
    wait_until(lambda: docker.restarts == ["couchdogs-screen-tv-1"])


def test_control_restart_failure_is_logged(fake, capsys):
    class Broken:
        def restart(self, name, timeout=15):
            raise api.DockerError(404, "No such container: couchdogs-screen-tv-1")

    srv = api.make_control(fake, Broken(), control_env())
    url = serve(srv)
    try:
        assert request(url + "/restart", "POST", {}, token=TOKEN)[0] == 202
        wait_until(lambda: "No such container" in capsys.readouterr().err)
    finally:
        srv.shutdown()
        srv.server_close()


def test_control_home(control, fake):
    fake._front = "es-de"
    status, body = request(control + "/home", "POST", {}, token=TOKEN)
    assert status == 200 and body["front"] is None
    assert fake.calls == [("go_home",)]


def test_control_stop_front(control, fake):
    fake._front = "es-de"
    assert request(control + "/stop-front", "POST", {}, token=TOKEN) == (202, {"stopping": "es-de"})
    wait_until(lambda: ("stop", "es-de") in fake.calls)


def test_control_stop_front_with_shell_in_front(control, fake):
    assert request(control + "/stop-front", "POST", {}, token=TOKEN) == (200, {"stopping": None})
    time.sleep(0.05)
    assert fake.calls == []


# --- the 1 s loop --------------------------------------------------------------

def test_reconcile_loop_survives_errors(fake, capsys):
    # The loop is what brings the TV back to the shell: nothing may end it.
    fake.reconcile_error = RuntimeError("garbled reply")
    stop = threading.Event()
    t = threading.Thread(target=api.reconcile_forever, args=(fake, stop, 0.01), daemon=True)
    t.start()
    wait_until(lambda: fake.calls.count(("reconcile",)) >= 3)
    fake.reconcile_error = None
    n = fake.calls.count(("reconcile",))
    wait_until(lambda: fake.calls.count(("reconcile",)) > n)
    stop.set()
    t.join(2)
    assert not t.is_alive()
    assert "garbled reply" in capsys.readouterr().err


def test_negative_content_length_is_400(internal, fake):
    # rfile.read(-1) would wait for the client to close: a hung handler.
    host, port = internal.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), timeout=2) as s:
        s.sendall(b"POST /launch HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                  b"Content-Length: -1\r\n\r\n{\"app_id\": \"es-de\"}")
        reply = b""
        while chunk := s.recv(4096):  # headers and body may come apart; the server closes
            reply += chunk
    assert reply.startswith(b"HTTP/1.0 400") and b"app_id" in reply
    assert fake.calls == []


def test_screens_loop_does_not_hold_the_tv_tick(fake):
    # Device screens' reconcile (and their 15 s idle stops) must not run on
    # the TV's tick: a blocked device pass would stop dead apps going Home and
    # the front refresh reaching padd.
    class Blocking:
        def __init__(self):
            self.entered, self.gate = threading.Event(), threading.Event()

        def reconcile(self):
            self.entered.set()
            self.gate.wait(5)

    devices, tv_stop, devices_stop = Blocking(), threading.Event(), threading.Event()
    tv = threading.Thread(target=api.reconcile_forever, args=(fake, tv_stop, 0.01), daemon=True)
    loop = threading.Thread(target=api.screens_forever, args=(devices, devices_stop, 0.01), daemon=True)
    tv.start()
    loop.start()
    try:
        assert devices.entered.wait(5)
        n = fake.calls.count(("reconcile",))
        wait_until(lambda: fake.calls.count(("reconcile",)) > n + 2)
    finally:
        devices.gate.set()
        devices_stop.set()
        tv_stop.set()
        tv.join(2)
        loop.join(2)


def test_a_busy_launch_is_409_with_where_and_what_to_offer(internal, fake):
    fake.busy = {"screen": "d0123456789ab", "title": "Plex", "join": True, "own": False}
    code, body = request(internal + "/launch", "POST", {"app_id": "plex"})
    assert code == 409
    assert body["busy"] == fake.busy and "already running" in body["error"]


def test_launch_own_is_passed_only_when_true(internal, fake):
    request(internal + "/launch", "POST", {"app_id": "plex", "own": True})
    request(internal + "/launch", "POST", {"app_id": "plex", "own": "yes"})
    assert fake.calls == [("launch", "plex", False, "own"), ("launch", "plex", False)]


# --- the household and the wizard (M7c) ---------------------------------------

def household_runner(tmp_path, installed=(), env_extra=None):
    """A real Runner with two catalogue apps (one watch, one play) and a real
    Household in tmp_path; `installed` are recipe ids whose image is here."""
    for name in ("plex", "es-de"):
        (tmp_path / "images" / name).mkdir(parents=True)
        (tmp_path / "images" / name / "Dockerfile").write_text("FROM scratch\n")
    env = {"COUCHDOGS_MEM_BUDGET": "8g", "IMAGES_DIR": str(tmp_path / "images"),
           "STATE_DIR": str(tmp_path / "state"), **(env_extra or {})}
    write_store(env, {
        "plex": "id: plex\ntitle: Plex\nimage: couchdogs-plex:local\nmem_limit: 2g\n"
                "store: {about: Watch things, kind: watch, size: 2g, build: plex, redistribute: false}\n",
        "es-de": "id: es-de\ntitle: EmulationStation\nimage: couchdogs-es-de:local\nmem_limit: 6g\n"
                 "store: {about: Play games, kind: play, size: 4g, build: es-de, redistribute: false}\n",
    })
    docker = FakeDocker()
    docker.images.clear()
    docker.images.update(f"couchdogs-{a}:local" for a in installed)
    run = runner_mod.Runner(env, docker, FakeScreen(), FakePadd())
    run.installer = fake_installer(env, docker)
    return run


@pytest.fixture
def hh(tmp_path):
    run = household_runner(tmp_path)
    srv = api.make_api(run, "127.0.0.1", 0, FakeScreens(run))
    url = serve(srv)
    yield run, url
    srv.shutdown()
    srv.server_close()


def test_household_on_a_fresh_host_offers_the_wizard(hh):
    run, url = hh
    status, view = request(url + "/household")
    assert status == 200
    assert view["wizard"] is True
    assert "password_set" not in view  # ADR 0031: there is no password any more
    assert view["web_port"] == 8970 and "web_url" not in view
    assert [a["id"] for a in view["watch"]] == ["plex"]
    assert [a["id"] for a in view["play"]] == ["es-de"]
    assert set(view["watch"][0]) == {"id", "title", "icon", "about", "size"}


def test_household_web_port_and_url_come_from_env(tmp_path):
    for i, (extra, port, url) in enumerate((({"WEB_PORT": "9000", "WEB_URL": "http://box.lan:9000"}, 9000, True),
                             ({"WEB_PORT": "nope", "WEB_URL": ""}, 8970, False),
                             ({"WEB_PORT": "70000"}, 8970, False))):
        view = household_runner(tmp_path / str(i), env_extra=extra).household_view()
        assert view["web_port"] == port
        assert ("web_url" in view) is url


def test_household_with_an_app_installed_has_no_wizard(tmp_path):
    # The owner's upgrade path: an app already here, so never the wizard.
    run = household_runner(tmp_path, installed=("es-de",))
    srv = api.make_api(run, "127.0.0.1", 0, FakeScreens(run))
    url = serve(srv)
    try:
        assert request(url + "/household")[1]["wizard"] is False
        assert request(url + "/household")[1]["watch"] == []
        assert request(url + "/household/wizard", "POST", {"apps": []})[0] == 409
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_code_route_shows_the_code_and_opens_its_window(hh):
    run, url = hh
    status, reply = request(url + "/household/code", "POST", {})
    assert status == 200
    assert set(reply) == {"code", "expires_in", "address", "last_login"}
    assert len(reply["code"]) == 6 and set(reply["code"]) <= set("0123456789")
    assert 0 < reply["expires_in"] <= 60
    assert reply["address"] is None  # no WEB_URL on this runner
    assert reply["last_login"] == 0  # nobody has signed in yet
    assert run.household.shown() is True
    assert run.household.check(reply["code"]) is True
    # Every ask pushes the window on: that is what a card's poll does while it
    # is up, so a code stays typable.
    until = run.household._shown_until()
    time.sleep(0.01)
    request(url + "/household/code", "POST", {})
    assert run.household._shown_until() > until


def test_the_code_address_is_web_url(tmp_path):
    # The card says where the page is; with no WEB_URL it says "the Couchdogs
    # page" instead (the runner cannot know the host's LAN address).
    run = household_runner(tmp_path, env_extra={"WEB_URL": "http://couch.lan:8970"})
    assert run.household_code()["address"] == "http://couch.lan:8970"


def test_the_code_address_falls_back_to_the_host_address_from_setup(tmp_path):
    # Setup leaves WEB_URL empty and writes the host's LAN address: without
    # this fallback no screen ever drew the QR (the shell adds the port).
    for i, (extra, address) in enumerate((
            ({"HOST_ADDRESS": "10.0.0.5"}, "http://10.0.0.5"),
            ({"HOST_ADDRESS": " 10.0.0.5 ", "WEB_URL": " "}, "http://10.0.0.5"),
            ({"HOST_ADDRESS": "10.0.0.5", "WEB_URL": "http://couch.lan:8970"}, "http://couch.lan:8970"),
            ({"HOST_ADDRESS": ""}, None))):
        run = household_runner(tmp_path / str(i), env_extra=extra)
        assert run.household_code()["address"] == address
        assert run.household_view().get("web_url") == address


def test_a_code_signs_in_only_while_a_screen_shows_one(hh, capsys):
    run, url = hh
    # Nothing shown: even the right code is refused like a wrong one, and the
    # runner says so in its log (never the code).
    code = run.household.code()
    assert request(url + "/household/login", "POST", {"code": code}) == (
        401, {"error": "wrong sign-in code"})
    assert request(url + "/household/login", "POST", {"code": "000000"})[0] == 401
    assert "sign-in code typed while no screen shows one" in capsys.readouterr().err
    shown = request(url + "/household/code", "POST", {})[1]["code"]
    status, reply = request(url + "/household/login", "POST", {"code": shown})
    assert status == 200 and set(reply) == {"token"}
    assert request(url + "/household/session", "POST", {"token": reply["token"]}) == (200, {})
    assert request(url + "/household/session", "POST", {"token": "1.2.3"})[0] == 401
    assert request(url + "/household/session", "POST", {"token": 5})[0] == 401
    # Typed the way it is read out: the space is ignored. The card asks again,
    # since the code above was spent by the sign-in that used it.
    now = request(url + "/household/code", "POST", {})[1]["code"]
    assert request(url + "/household/login", "POST", {"code": now[:3] + " " + now[3:]})[0] == 200


def test_a_sign_in_spends_the_code_and_moves_last_login(hh):
    # ADR 0031: one sign-in per card opening. The card reads last_login and
    # closes itself, instead of leaving digits on the screen that no longer work.
    run, url = hh
    shown = request(url + "/household/code", "POST", {})[1]
    assert shown["last_login"] == 0
    assert request(url + "/household/login", "POST", {"code": shown["code"]})[0] == 200
    # The card's last poll lands after the sign-in: it says what it had seen, so
    # the runner does not reopen the window the login closed.
    after = request(url + "/household/code", "POST", {"last_login": shown["last_login"]})[1]
    assert after["last_login"] > shown["last_login"]
    assert run.household.shown() is False
    assert request(url + "/household/login", "POST", {"code": shown["code"]})[0] == 401
    # A card opened after the sign-in (nothing seen yet) shows a code that works.
    fresh = request(url + "/household/code", "POST", {})[1]
    assert run.household.shown() is True
    assert request(url + "/household/login", "POST", {"code": fresh["code"]})[0] == 200


def test_sign_out_ends_every_session(hh):
    run, url = hh

    # A code is spent by the sign-in that used it, so each one asks the card
    # again (ADR 0031).
    def sign_in():
        code = request(url + "/household/code", "POST", {})[1]["code"]
        return request(url + "/household/login", "POST", {"code": code})[1]["token"]

    token = sign_in()
    assert request(url + "/household/session", "POST", {"token": token}) == (200, {})
    # From the TV, the LAN page (no screen to name) and a device: the same end.
    assert request(url + "/household/signout", "POST", {}) == (200, {})
    assert request(url + "/household/session", "POST", {"token": token})[0] == 401
    token = sign_in()
    assert request(url + "/household/signout", "POST", {"page": True}) == (200, {})
    assert request(url + "/household/session", "POST", {"token": token})[0] == 401
    token = sign_in()
    assert request(url + "/screens/d0123456789ab/household/signout", "POST", {}) == (200, {})
    assert request(url + "/household/session", "POST", {"token": token})[0] == 401


@pytest.mark.parametrize("body", [{}, {"code": 123456}, {"code": None}, "nope"])
def test_household_login_bad_bodies_are_400(hh, body):
    run, url = hh
    assert request(url + "/household/login", "POST", body)[0] == 400
    assert run.household.shown() is False


def test_household_wizard_bad_bodies_are_400(hh):
    run, url = hh
    for body in ({}, "nope", {"apps": "plex"}, {"apps": [1]}, {"apps": ["nope"]}):
        assert request(url + "/household/wizard", "POST", body)[0] == 400, body
    # Nothing happened: the wizard is still due and nothing is queued.
    assert run.household.wizard_done is False
    assert [a["state"] for a in run.store()["apps"]] == ["install", "install"]


def test_wizard_queues_in_order_and_runs_once(hh):
    run, url = hh
    body = {"apps": ["es-de", "plex"]}
    assert request(url + "/household/wizard", "POST", body) == (200, {"queued": ["es-de", "plex"]})
    assert run.household.wizard_done
    assert [app.recipe.id for app in run.installer._queue] == ["es-de", "plex"]
    assert request(url + "/household/wizard", "POST", body)[0] == 409
    view = request(url + "/household")[1]
    assert view["wizard"] is False and view["watch"] == [] and view["play"] == []


def test_a_stray_password_key_is_ignored(hh):
    # ADR 0031: the wizard takes the picks and nothing else, so a page from
    # before it that still sends a password is not refused for it, and nothing
    # of it is stored.
    run, url = hh
    assert request(url + "/household/wizard", "POST",
                   {"apps": [], "password": "acid acorn acre"}) == (200, {"queued": []})
    assert run.household.wizard_done is True
    assert "password" not in run.household.path.read_text()


def test_wizard_refuses_everything_when_the_picks_do_not_fit_on_disk(tmp_path):
    # Final review I1: nothing is queued when a later pick hits the disk check.
    # 10 GB free: Plex alone fits (1 x 2 + 5), both do not (2 + 4 + 5).
    run = household_runner(tmp_path)
    run.installer.statvfs = lambda path: SimpleNamespace(f_bavail=10 * 1024**2, f_frsize=1024)
    with pytest.raises(install.InstallError) as e:
        run.household_wizard(["plex", "es-de"])
    assert e.value.code == install.DISK_CODE
    assert run.household.wizard_done is False
    assert run.installer._queue == []
    # A retry with fewer picks goes through.
    assert run.household_wizard(["plex"]) == {"queued": ["plex"]}
    assert run.household.wizard_done is True


def test_two_wizard_posts_at_once_queue_installs_once(hh):
    run, url = hh
    calls = []
    real = run.install
    run.install = lambda app_id: (calls.append(app_id), real(app_id))[1]
    codes = []
    body = {"apps": ["plex"]}
    threads = [threading.Thread(target=lambda: codes.append(request(url + "/household/wizard", "POST", body)[0]))
               for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [200, 409, 409, 409] and calls == ["plex"]


def test_a_device_home_meets_the_wizard_and_the_code_too(hh):
    # A household may have no TV: the first device's home must get the wizard,
    # through its shell's RUNNER_URL (/screens/<device>).
    run, url = hh
    dev = url + "/screens/d0123456789ab"
    status, view = request(dev + "/household")
    assert status == 200 and view["wizard"] is True
    assert [a["id"] for a in view["play"]] == ["es-de"]
    status, reply = request(dev + "/household/code", "POST", {})
    assert status == 200 and len(reply["code"]) == 6
    assert request(dev + "/household/wizard", "POST", {"apps": ["plex"]}) == (200, {"queued": ["plex"]})
    # Done once for the household: the TV's poll drops it too.
    assert request(url + "/household")[1]["wizard"] is False
    # Not a device id, or the web service's own calls: refused.
    assert request(url + "/screens/nope/household")[0] == 400
    assert request(url + "/screens/nope/household/code", "POST", {})[0] == 400
    assert request(url + "/screens/nope/household/signout", "POST", {})[0] == 400
    for path in ("/household/login", "/household/session"):
        assert request(dev + path, "POST", {"code": "123456", "token": "x"})[0] == 404


def test_household_never_logs_a_code_a_key_or_a_token(hh, capsys):
    run, url = hh
    code = request(url + "/household/code", "POST", {})[1]["code"]
    wrong = "000000" if code != "000000" else "111111"
    request(url + "/household/login", "POST", {"code": wrong})
    token = request(url + "/household/login", "POST", {"code": code})[1]["token"]
    request(url + "/household/session", "POST", {"token": token})
    request(url + "/household/wizard", "POST", {"apps": []})
    out = capsys.readouterr()
    text = out.out + out.err
    assert "household" in text  # the request lines are there
    stored = run.household._read()
    for secret in (code, wrong, token, stored["code_key"], stored["secret"]):
        assert secret not in text


def test_mounts_check_names_the_missing_folder(tmp_path):
    state, apps = tmp_path / "runner", tmp_path / "apps"
    assert "DATA_DIR/runner" in api.missing_mounts(state, apps)
    state.mkdir()
    assert "DATA_DIR/apps" in api.missing_mounts(state, apps)
    apps.mkdir()
    assert api.missing_mounts(state, apps) is None


# --- The store's icons and its household line (Task 5) -----------------------

def get_raw(url):
    """(status, content type, bytes): the icon route is not JSON."""
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.headers.get("Content-Type"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type"), e.read()


def test_the_store_icon_is_the_cached_file_with_its_type(tmp_path):
    run = household_runner(tmp_path)
    icon = Path(run.env["STATE_DIR"]) / "store" / "icons" / "plex" / "plex.svg"
    icon.parent.mkdir(parents=True, exist_ok=True)
    icon.write_bytes(b"<svg>p</svg>")
    srv = api.make_api(run, "127.0.0.1", 0, FakeScreens(run))
    url = serve(srv)
    try:
        status, ctype, body = get_raw(url + "/store/icon/plex")
        assert (status, ctype, body) == (200, "image/svg+xml", b"<svg>p</svg>")
        # Only ids the verified index lists: nothing from the request is a path.
        assert get_raw(url + "/store/icon/nope")[0] == 404
        assert get_raw(url + "/store/icon/..%2F..%2Fetc%2Fpasswd")[0] == 404
        # A device's shell asks under its own prefix (RUNNER_URL ends in
        # /screens/<device>): the same household icon, the same refusals.
        assert get_raw(url + "/screens/d1/store/icon/plex") == (200, "image/svg+xml", b"<svg>p</svg>")
        assert get_raw(url + "/screens/d1/store/icon/nope")[0] == 404
        assert get_raw(url + "/screens/d1/store/icon/..%2F..%2Fetc%2Fpasswd")[0] == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_store_says_which_household_line_applies(tmp_path):
    run = household_runner(tmp_path)
    # No STORE_INDEX: nothing to fetch, token or not. The fetch is rate
    # limited, so the second look is forced.
    assert run.store()["store_error"] == "Store not set up"
    (Path(run.env["STATE_DIR"]) / "store-token").write_text("a-token\n")
    run.storeindex.refresh(force=True)
    assert run.store()["store_error"] == "Store not set up"


def test_the_store_token_never_reaches_a_response_a_log_or_the_tv(tmp_path, capsys):
    sentinel = "sentinel-store-token-do-not-leak"
    run = household_runner(tmp_path)
    (Path(run.env["STATE_DIR"]) / "store-token").write_text(sentinel + "\n")
    srv = api.make_api(run, "127.0.0.1", 0, FakeScreens(run))
    url = serve(srv)
    seen = []
    try:
        for path in ("/store", "/home", "/household", "/screens/tv/store"):
            status, body = request(url + path)
            seen.append(json.dumps(body))
        status, _ctype, body = get_raw(url + "/store/icon/plex")
        seen.append(body.decode(errors="replace"))
        # A refused install too: its error text is written for the couch.
        status, body = request(url + "/store/install", "POST", {"app_id": "plex"})
        seen.append(json.dumps(body))
    finally:
        srv.shutdown()
        srv.server_close()
    assert sentinel not in "\n".join(seen)
    assert sentinel not in capsys.readouterr().err


def test_the_household_view_carries_the_store_line_when_the_wizard_is_due(tmp_path):
    run = household_runner(tmp_path)
    view = run.household_view()
    assert view["wizard"] is True
    assert view["store_error"] == "Store not set up"


def test_home_answers_while_a_store_fetch_is_blocked(tmp_path):
    # The TV must never wait on the internet: a blocked fetch is one thread,
    # and /home and /store draw the cache meanwhile.
    run = household_runner(tmp_path)
    (Path(run.env["STATE_DIR"]) / "store-token").write_text("a-token\n")
    run.storeindex.host, run.storeindex.repo = "ghcr.io", "acme/couchdogs-store-index"
    started, release = threading.Event(), threading.Event()

    class Blocking:
        def manifest(self, ref):
            started.set()
            release.wait(10)
            raise oci.RegistryError("registry answered 401")

    run.storeindex.registry = lambda host, repo, token: Blocking()
    srv = api.make_api(run, "127.0.0.1", 0, FakeScreens(run))
    url = serve(srv)
    try:
        assert run.storeindex.start_refresh(force=True) is True
        assert started.wait(5)
        began = time.monotonic()
        # No image is installed here, so the home is empty; what matters is
        # that it answered while the fetch was still holding the registry.
        status, home = request(url + "/home")
        assert status == 200 and home["apps"] == []
        status, store = request(url + "/store")
        assert status == 200 and {a["id"] for a in store["apps"]} == {"plex", "es-de"}
        assert time.monotonic() - began < 2
    finally:
        release.set()
        deadline = time.monotonic() + 10
        while run.storeindex._lock.locked() and time.monotonic() < deadline:
            time.sleep(0.01)
        srv.shutdown()
        srv.server_close()


# --- the notify API (ADR 0033) ---------------------------------------------

def test_volume_route(internal, fake):
    assert request(internal + "/volume", "POST", {"change": "up"}) == (200, {"volume": 55, "muted": False})
    assert request(internal + "/volume", "POST", {"change": "louder"})[0] == 400
    assert fake.calls[-2:] == [("volume", "up"), ("volume", "louder")]


def test_local_route_records_the_counts_and_refuses_junk(internal, fake):
    # padd's own inputs (ADR 0038 amendment): the TV home reads them.
    assert request(internal + "/local", "POST", {"pads": 0, "keys": 2}) == (200, {})
    assert ("set_local", 0, 2) in fake.calls
    for body in ({"pads": -1, "keys": 0}, {"pads": 0}, {"pads": 1, "keys": "2"},
                 {"pads": True, "keys": 0}, {"pads": 1.0, "keys": 0}, {"pads": 1, "keys": None}):
        assert request(internal + "/local", "POST", body)[0] == 400, body
    assert ("set_local", -1, 0) not in fake.calls


def test_inputs_route_records_each_screen_and_refuses_junk(internal, fake):
    # padd's POST /inputs: the counts and each screen's controller indicator.
    pad = {"kind": "pad", "player": 1, "battery": 40, "charging": True}
    body = {"pads": 1, "keys": 0, "screens": {"tv": [pad, {"kind": "keyboard", "player": None}]}}
    assert request(internal + "/inputs", "POST", body) == (200, {})
    assert ("set_inputs", 1, 0, {"tv": [pad, {"kind": "keyboard", "player": None,
                                              "battery": None, "charging": False}]}) in fake.calls
    # Only the outer shape is refused: one bad entry is dropped, the rest
    # kept, so a stray pad cannot blank every home's indicator.
    for junk in ({"pads": 1, "keys": 0}, {"pads": 1, "keys": 0, "screens": []},
                 {"pads": -1, "keys": 0, "screens": {}}):
        assert request(internal + "/inputs", "POST", junk)[0] == 400, junk
    for bad in ({"kind": "joystick"}, dict(pad, battery=101), dict(pad, player="1"),
                dict(pad, player=17), dict(pad, address="aa:bb"),
                dict(pad, family="atari"), dict(pad, kind="remote", family="xbox"),
                "not an object"):
        screens = {"tv": [pad, bad, {"kind": "keyboard", "player": None}]}
        assert request(internal + "/inputs", "POST",
                       {"pads": 1, "keys": 0, "screens": screens}) == (200, {}), bad
        # The two good entries stay; only the bad one is gone.
        assert fake.calls[-1] == ("set_inputs", 1, 0, {"tv": [
            dict(pad), {"kind": "keyboard", "player": None, "battery": None,
                        "charging": False}]}), bad
    # A Bluetooth pad's address goes through to the registry (which drops it).
    body["screens"]["tv"] = [dict(pad, address="AA:BB:CC:DD:EE:01")]
    assert request(internal + "/inputs", "POST", body) == (200, {})
    assert fake.calls[-1][3]["tv"][0]["address"] == "AA:BB:CC:DD:EE:01"
    # A pad's face-button family reaches the home, for the shell's labels.
    body["screens"]["tv"] = [dict(pad, family="nintendo")]
    assert request(internal + "/inputs", "POST", body) == (200, {})
    assert fake.calls[-1][3]["tv"][0]["family"] == "nintendo"


def test_inputs_drops_over_cap_and_logs(capsys):
    # Review: a 17th player used to reject the whole report. The cap is the
    # same 16 padd now numbers at, and the dropped entry says so in the log.
    good = {"kind": "pad", "player": 16, "battery": 40, "charging": False}
    over = {"kind": "pad", "player": api.MAX_PLAYERS + 1, "battery": None, "charging": False}
    assert api._inputs({"tv": [good, over]}) == {"tv": [good]}
    assert "player 17" in capsys.readouterr().err


def test_notify_draws_a_pill_and_answers_shown(internal, fake):
    # The one notice path every screen uses; a missing drawer is a false answer,
    # never an error a caller (or the join it announces) has to handle.
    assert request(internal + "/notify", "POST",
                   {"op": "toast", "text": "Hi", "seconds": 4}) == (200, {"shown": True})
    assert request(internal + "/screens/d0123456789ab/notify", "POST",
                   {"op": "dance"}) == (200, {"shown": True})
    assert fake.calls[-2:] == [("notify", "tv", {"op": "toast", "text": "Hi", "seconds": 4}),
                               ("notify", "d0123456789ab", {"op": "dance"})]
