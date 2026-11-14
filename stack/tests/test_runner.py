import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import runner as runner_mod
from focus import SHELL_APPID, Window

GB = 1024**3

RECIPES = {
    "es-de": """
id: es-de
title: EmulationStation
image: couchdogs-es-de:local
mem_limit: 6g
home: WolfES-DE
copies: one
""",
    "plex": """
id: plex
title: Plex
image: couchdogs-plex:local
mem_limit: 4g
home: CouchdogsPlex
copies: one
home_gesture: long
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
        self.calls = []

    def add(self, name, labels, state="running", mounts=(), memory=0):
        self.containers[name] = {"labels": dict(labels), "state": state,
                                 "mounts": list(mounts), "memory": memory}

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
                "State": {"Status": c["state"], "Running": c["state"] == "running"},
                "HostConfig": {"Memory": c["memory"]}}

    def image_inspect(self, image):
        return {"Id": image} if image in self.images else None

    def pull(self, image):
        self.calls.append(("pull", image))
        self.images.add(image)

    def create(self, name, body):
        self.calls.append(("create", name, body))
        self.add(name, body["Labels"], state="created",
                 memory=body["HostConfig"]["Memory"])
        return "id-" + name

    def start(self, name):
        self.calls.append(("start", name))
        self.containers[name]["state"] = "running"

    def stop(self, name, timeout=15):
        self.calls.append(("stop", name, timeout))
        self.containers[name]["state"] = "exited"

    def remove(self, name, **kw):
        self.calls.append(("remove", name, kw))
        del self.containers[name]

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
        return self.base if self.up else None

    def set_baselayer(self, appid):
        if not self.up:
            return False
        self.base = appid
        self.base_sets.append(appid)
        return True

    def focused(self):
        return self.base


class FakePadd:
    def __init__(self):
        self.calls = []

    def front(self, screen, container, gesture):
        self.calls.append(("front", screen, container, gesture))

    def forget(self, container):
        self.calls.append(("forget", container))


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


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
    }


@pytest.fixture
def r(env):
    docker, screen, padd, clock = FakeDocker(), FakeScreen(), FakePadd(), Clock()
    run = runner_mod.Runner(env, docker, screen, padd, clock=clock)
    run.docker, run.screen, run.padd, run.clock = docker, screen, padd, clock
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


def test_state_has_no_side_effects(r):
    r.launch("es-de")
    calls, sets, padd = list(r.docker.calls), list(r.screen.base_sets), list(r.padd.calls)
    first, second = r.state(), r.state()
    assert first == second
    assert r.screen.base == 1000
    assert r.screen.base_sets == sets and r.padd.calls == padd
    assert all(c[0] == "list" for c in r.docker.calls[len(calls):])
    apps = {a["id"]: a for a in first["apps"]}
    assert apps["es-de"] == {"id": "es-de", "title": "EmulationStation", "icon": "",
                             "running": True, "front": True}
    assert apps["plex"]["running"] is False and apps["plex"]["front"] is False
    assert "broken" not in apps
    assert any("broken.yaml" in e for e in first["errors"])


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


def test_needs_stop_when_over_budget(r):
    r.launch("es-de")
    before = list(r.docker.calls)
    assert r.launch("plex") == {"needs_stop": ["es-de"]}
    assert [c for c in r.docker.calls[len(before):] if c[0] != "list"] == []
    assert r.docker.containers["couchdogs-tv-es-de"]["state"] == "running"
    assert r.screen.base == 1000


def test_needs_stop_oldest_first(r, env):
    for rid, size in (("a", "3g"), ("b", "3g")):
        Path(env["RECIPES_DIR"], f"{rid}.yaml").write_text(
            f"id: {rid}\ntitle: {rid}\nimage: couchdogs-{rid}:local\nmem_limit: {size}\n")
    r.docker.add("couchdogs-tv-b", app_labels("b", 1001, started=200))
    r.docker.add("couchdogs-tv-a", app_labels("a", 1000, started=100))
    # 6g used, Plex 4g: freeing the oldest (a, 3g) is enough.
    assert r.launch("plex") == {"needs_stop": ["a"]}
    r.docker.add("couchdogs-tv-es-de", app_labels("es-de", 1002, started=50))
    # 12g used: es-de (6g) and a (3g) leave 3g, plus 4g fits.
    assert r.launch("plex") == {"needs_stop": ["es-de", "a"]}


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


def test_refuses_home_in_use_by_wolf(r):
    # Review Focus 2: Wolf started ES-DE for the handheld on the same profile folder.
    r.docker.add("WolfES-DE_123", {"com.docker.compose.project": "x"}, mounts=[
        ("/srv/couchdogs/data/profile-data/user/WolfES-DE", "/home/retro")])
    with pytest.raises(runner_mod.RunnerError, match="already running on another device"):
        r.launch("es-de")
    assert r.docker.named("create") == []
    assert r.docker.named("stop") == []
    # Plex has its own folder: not affected.
    assert r.launch("plex") == {"started": "plex"}


def test_home_of_a_stopped_wolf_app_is_free(r):
    r.docker.add("WolfES-DE_123", {}, state="exited", mounts=[
        ("/srv/couchdogs/data/profile-data/user/WolfES-DE", "/home/retro")])
    assert r.launch("es-de") == {"started": "es-de"}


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
    Path(env["RECIPES_DIR"], "tiny.yaml").write_text(
        "id: tiny\ntitle: Tiny\nimage: couchdogs-plex:local\nmem_limit: 1g\n")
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


def test_pulls_missing_image_once(r):
    r.docker.images.discard("couchdogs-plex:local")
    r.launch("plex")
    assert r.docker.named("pull") == [("pull", "couchdogs-plex:local")]
    assert [c[0] for c in r.docker.calls if c[0] in ("pull", "create")] == ["pull", "create"]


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
    gate = threading.Event()
    real_create = r.docker.create

    def slow_create(name, body):
        gate.wait(2)
        return real_create(name, body)
    r.docker.create = slow_create
    results = []
    threads = [threading.Thread(target=lambda: results.append(r.launch("es-de"))) for _ in range(2)]
    for t in threads:
        t.start()
    gate.set()
    for t in threads:
        t.join(5)
    assert len(r.docker.named("create")) == 1
    assert {"started": "es-de"} in results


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
    assert got == [("/front", {"screen": "tv", "container": "couchdogs-tv-es-de", "gesture": "short"}),
                   ("/forget", {"container": "couchdogs-tv-es-de"})]


def test_padd_down_is_logged_not_raised(capsys):
    padd = runner_mod.PaddClient("http://127.0.0.1:9")
    padd.front("tv", "couchdogs-tv-shell", "short")
    padd.forget("x")
    assert "padd" in capsys.readouterr().err


def test_reconcile_during_launch_leaves_containers_alone(r):
    # A launch holds the lock (a long pull): no cleanup or Home from a stale
    # view, but the baselayer is still kept.
    r.launch("es-de")
    r.docker.containers["couchdogs-tv-es-de"]["state"] = "exited"
    r.screen.base = None
    with r._launch_lock:
        r.reconcile()
    assert "couchdogs-tv-es-de" in r.docker.containers
    assert r.front() == "es-de" and r.screen.base == 1000
    r.reconcile()
    assert r.front() is None and r.screen.base == SHELL_APPID
