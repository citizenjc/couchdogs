import json
import socket
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import STACK

sys.path.insert(0, str(STACK / "shell"))
import server  # noqa: E402

# --- the runner behind the shell ---------------------------------------------

@pytest.fixture
def runner_api():
    """A fake runner internal API: records posts, answers from `replies`."""
    state = {"posts": [], "replies": {}}

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.startswith("/store/icon/"):
                # The runner's icon route: bytes, not JSON, and 404 by id.
                if self.path != "/store/icon/plex":
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = b"<svg/>"
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.reply(*state["replies"].get(("GET", self.path), (200, {
                "apps": [{"id": "es-de", "title": "EmulationStation", "icon": "", "running": False,
                          "front": False}],
                "errors": ["broken.yaml: no image"]})))

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["posts"].append((self.path, body))
            self.reply(*state["replies"].get(("POST", self.path), (200, {"started": body.get("app_id")})))

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    state["url"] = f"http://127.0.0.1:{srv.server_address[1]}"
    yield state
    srv.shutdown()
    srv.server_close()


def runner_shell(runner_api):
    return server.RunnerShell({"RUNNER_URL": runner_api["url"] + "/"})


def test_runner_backend_default_url():
    assert server.RunnerShell({}).url == "http://runner:8980"


def test_runner_home_passes_apps_and_errors(runner_api):
    home = runner_shell(runner_api).home()
    assert home["apps"][0]["id"] == "es-de" and home["errors"] == ["broken.yaml: no image"]


def test_runner_launch_returns_needs_stop_unchanged(runner_api):
    runner_api["replies"][("POST", "/launch")] = (200, {"needs_stop": ["plex", "es-de"]})
    assert runner_shell(runner_api).launch("2") == {"needs_stop": ["plex", "es-de"]}
    assert runner_api["posts"] == [("/launch", {"app_id": "2", "confirm_stop": False})]


def test_runner_launch_confirmed(runner_api):
    assert runner_shell(runner_api).launch("2", confirm_stop=True) == {"started": "2"}
    assert runner_api["posts"] == [("/launch", {"app_id": "2", "confirm_stop": True})]


def test_runner_stop(runner_api):
    runner_shell(runner_api).stop("es-de")
    assert runner_api["posts"] == [("/stop", {"app_id": "es-de"})]


def test_runner_error_reaches_the_page(runner_api):
    runner_api["replies"][("POST", "/launch")] = (400, {"error": "Big needs 10 GB, budget is 8 GB"})
    with pytest.raises(server.ShellError, match="needs 10 GB"):
        runner_shell(runner_api).launch("big")


def test_runner_down():
    s = server.RunnerShell({"RUNNER_URL": "http://127.0.0.1:9"})
    with pytest.raises(server.ShellError, match="runner is not reachable"):
        s.home()


def test_page_confirm_stop_reaches_the_runner(runner_api, tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    srv = server.make_server(runner_shell(runner_api), web, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert post(url + "/api/launch", {"app_id": "plex", "confirm_stop": True}) == (200, {"started": "plex"})
        assert post(url + "/api/launch", {"app_id": "plex"})[0] == 200
        assert runner_api["posts"] == [("/launch", {"app_id": "plex", "confirm_stop": True}),
                                       ("/launch", {"app_id": "plex", "confirm_stop": False})]
    finally:
        srv.shutdown()
        srv.server_close()


# --- over HTTP ---------------------------------------------------------------

@pytest.fixture
def http(runner_api, tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<h1>home</h1>")
    (web / "brand").mkdir()
    (web / "brand" / "f.ttf").write_bytes(b"font")
    (web / "brand" / "i.svg").write_text("<svg/>")
    (tmp_path / "outside.txt").write_text("private")
    srv = server.make_server(runner_shell(runner_api), web, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.headers.get("Content-Type"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type"), e.read()


def post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_serves_page(http):
    status, ctype, body = get(http + "/")
    assert status == 200 and body == b"<h1>home</h1>" and ctype.startswith("text/html")


def test_brand_files_typed(http):
    # Firefox needs real types for the brand font and icon.
    assert get(http + "/brand/f.ttf")[1] == "font/ttf"
    assert get(http + "/brand/i.svg")[1] == "image/svg+xml"


def test_no_files_outside_web(http):
    for path in ("/../outside.txt", "/%2e%2e/outside.txt", "/..%2foutside.txt"):
        status, _, body = get(http + path)
        assert status == 404 and b"private" not in body, path


def test_api_over_http(http, runner_api):
    status, _, body = get(http + "/api/home")
    assert status == 200 and json.loads(body)["apps"][0]["id"] == "es-de"
    assert post(http + "/api/launch", {"app_id": "es-de"}) == (200, {"started": "es-de"})
    runner_api["replies"][("POST", "/launch")] = (400, {"error": "no app 'nope'"})
    status, body = post(http + "/api/launch", {"app_id": "nope"})
    assert status == 400 and "no app" in body["error"]
    status, body = post(http + "/api/launch", "not an object")
    assert status == 400


def test_unexpected_error_is_reported(tmp_path):
    # An odd reply must reach the page as an error, not a dropped connection
    # that looks like "the runner is down".
    class Broken:
        def launch(self, app_id, confirm_stop=False):
            raise KeyError("video_width")

    web = tmp_path / "web"
    web.mkdir()
    srv = server.make_server(Broken(), web, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    try:
        status, body = post(f"http://127.0.0.1:{srv.server_address[1]}/api/launch", {"app_id": "1"})
        assert status == 500 and "internal error" in body["error"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_bad_path_is_not_found(http):
    status, _, _ = get(http + "/%00")
    assert status == 404




def test_runner_home(runner_api):
    runner_api["replies"][("POST", "/home")] = (200, {"apps": [], "errors": []})
    assert runner_shell(runner_api).go_home() == {"apps": [], "errors": []}
    assert runner_api["posts"] == [("/home", {})]


def test_page_home_over_http(http, runner_api):
    # The start card's Back: the shell goes back in front without the app
    # stopping, and no app_id is needed for that.
    runner_api["replies"][("POST", "/home")] = (200, {"apps": [], "errors": []})
    assert post(http + "/api/home", {}) == (200, {"apps": [], "errors": []})
    assert runner_api["posts"] == [("/home", {})]


# --- joining the TV (M6c) -----------------------------------------------------

DEVICE_HOME = {"apps": [], "errors": [], "join": [{"screen": "tv", "title": "TV"}], "joined": None}


def test_home_passes_join_and_joined_through(http, runner_api):
    runner_api["replies"][("GET", "/home")] = (200, DEVICE_HOME)
    status, _, body = get(http + "/api/home")
    home = json.loads(body)
    assert status == 200
    assert home["join"] == [{"screen": "tv", "title": "TV"}] and home["joined"] is None


def test_join_forwards_to_the_runner(http, runner_api):
    joined = {**DEVICE_HOME, "joined": "tv"}
    runner_api["replies"][("POST", "/join")] = (200, joined)
    assert post(http + "/api/join", {"screen": "tv"}) == (200, joined)
    assert runner_api["posts"] == [("/join", {"screen": "tv"})]


def test_join_shows_the_runners_refusal(http, runner_api):
    runner_api["replies"][("POST", "/join")] = (400, {"error": "unknown screen"})
    assert post(http + "/api/join", {"screen": "d000000000001"}) == (400, {"error": "unknown screen"})


def test_join_shows_why_the_tv_cannot_be_joined(http, runner_api):
    # The runner's 409 when the TV has no picture: the page says it as is.
    runner_api["replies"][("POST", "/join")] = (409, {"error": "the TV is not on"})
    status, reply = post(http + "/api/join", {"screen": "tv"})
    assert status >= 400 and reply == {"error": "the TV is not on"}


def test_tv_join_of_a_device_forwards_to_the_runner(http, runner_api):
    # On the TV the same call reaches the runner's TV /join (M6c2).
    tv_home = {"apps": [], "errors": [], "join": [{"screen": "d00000000beef", "title": "Device beef"}],
               "joined": "d00000000beef"}
    runner_api["replies"][("POST", "/join")] = (200, tv_home)
    assert post(http + "/api/join", {"screen": "d00000000beef"}) == (200, tv_home)
    assert runner_api["posts"] == [("/join", {"screen": "d00000000beef"})]


def test_tv_join_of_a_device_shows_the_runners_409(http, runner_api):
    runner_api["replies"][("POST", "/join")] = (409, {"error": "that screen has no picture yet"})
    status, reply = post(http + "/api/join", {"screen": "d00000000beef"})
    assert status >= 400 and reply == {"error": "that screen has no picture yet"}


@pytest.mark.parametrize("body", [{}, {"screen": 7}, {"screen": ""}, "tv"])
def test_join_needs_a_screen(http, runner_api, body):
    status, reply = post(http + "/api/join", body)
    assert status == 400 and "screen" in reply["error"]
    assert runner_api["posts"] == []


# --- who watches this screen (M6c) -------------------------------------------

WATCHED_HOME = {**DEVICE_HOME, "watchers": [{"screen": "tv", "title": "The TV"}]}


def test_unshare_forwards_to_the_runner(http, runner_api):
    # The same path on every home: a device shell's RUNNER_URL already ends in
    # /screens/<device>, so the runner reads it as that screen's own home.
    watched = {**DEVICE_HOME, "watchers": []}
    runner_api["replies"][("POST", "/unshare")] = (200, watched)
    assert post(http + "/api/unshare", {"screen": "tv"}) == (200, watched)
    assert runner_api["posts"] == [("/unshare", {"screen": "tv"})]


def test_unshare_shows_the_runners_refusal(http, runner_api):
    runner_api["replies"][("POST", "/unshare")] = (400, {"error": "unknown screen: 'kitchen'"})
    assert post(http + "/api/unshare", {"screen": "kitchen"}) == (
        400, {"error": "unknown screen: 'kitchen'"})


@pytest.mark.parametrize("body", [{}, {"screen": 7}, {"screen": ""}, "tv"])
def test_unshare_needs_a_screen(http, runner_api, body):
    status, reply = post(http + "/api/unshare", body)
    assert status == 400 and "screen" in reply["error"]
    assert runner_api["posts"] == []


# --- the app left behind on a screen this device joined (ADR 0033 amendment) --

LEFT_NOTE = {"screen": "tv", "app_id": "plex", "title": "Plex", "screen_name": "The TV"}


def test_the_home_carries_the_left_note(http, runner_api):
    runner_api["replies"][("GET", "/home")] = (200, {**DEVICE_HOME, "left": LEFT_NOTE})
    status, _, body = get(http + "/api/home")
    assert status == 200 and json.loads(body)["left"] == LEFT_NOTE


def test_dismissing_the_left_card_tells_the_runner(http, runner_api):
    runner_api["replies"][("POST", "/left")] = (200, DEVICE_HOME)
    assert post(http + "/api/left", {}) == (200, DEVICE_HOME)
    assert runner_api["posts"] == [("/left", {})]


def test_close_it_sends_that_app_only(http, runner_api):
    runner_api["replies"][("POST", "/left")] = (200, DEVICE_HOME)
    assert post(http + "/api/left", {"app_id": "plex"}) == (200, DEVICE_HOME)
    assert runner_api["posts"] == [("/left", {"app_id": "plex"})]


def test_the_left_route_shows_the_runners_refusal(http, runner_api):
    runner_api["replies"][("POST", "/left")] = (
        400, {"error": "that app is not the one this home left"})
    assert post(http + "/api/left", {"app_id": "es-de"}) == (
        400, {"error": "that app is not the one this home left"})


@pytest.mark.parametrize("body", [{"app_id": 7}, {"app_id": ""}])
def test_a_left_app_id_must_be_a_string(http, runner_api, body):
    status, reply = post(http + "/api/left", body)
    assert status == 400 and "app_id" in reply["error"]
    assert runner_api["posts"] == []


# --- the pair socket behind the shell ----------------------------------------

@pytest.fixture
def pair_socket(tmp_path):
    """A fake pair socket: one JSON line in, one out, then the server closes."""
    path = tmp_path / "pair.sock"
    state = {"requests": [], "reply": lambda request: {"pending": []}, "stop": threading.Event()}
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    sock.listen()
    sock.settimeout(0.1)  # so the thread sees the stop flag

    def serve():
        while not state["stop"].is_set():
            try:
                conn, _ = sock.accept()
            except OSError:  # including the accept timeout
                continue
            with conn:
                try:
                    state["requests"].append(json.loads(conn.makefile("rb").readline()))
                    conn.sendall(json.dumps(state["reply"](state["requests"][-1])).encode() + b"\n")
                except (OSError, ValueError):  # the test does not care about this one
                    pass

    threading.Thread(target=serve, daemon=True).start()
    yield state, str(path)
    state["stop"].set()
    sock.close()


def pair_shell(runner_api, path: str) -> "server.RunnerShell":
    return server.RunnerShell({"RUNNER_URL": runner_api["url"], "PAIR_SOCKET": path})


@pytest.fixture
def pair_http(runner_api, pair_socket, tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    state, path = pair_socket
    srv = server.make_server(pair_shell(runner_api, path), web, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", state
    srv.shutdown()
    srv.server_close()


def test_pair_socket_default_path():
    assert server.PairSocket({}).path == "/run/couchdogs-pair/pair.sock"


def test_home_carries_the_waiting_devices(runner_api, pair_socket):
    state, path = pair_socket
    state["reply"] = lambda request: {"pending": [
        {"id": "a1b2c3d4", "name": "roth", "address": "203.0.113.5", "waiting_s": 3}]}
    home = pair_shell(runner_api, path).home()
    # The page draws a card from these three; waiting_s is the server's business.
    assert home["pairing"] == [{"id": "a1b2c3d4", "name": "roth", "address": "203.0.113.5"}]
    assert home["apps"][0]["id"] == "es-de"
    assert state["requests"] == [{"op": "list"}]


def test_home_without_the_socket_has_no_pairing(runner_api, tmp_path):
    # The server not running (or restarted) costs the PIN card, never the home screen.
    home = pair_shell(runner_api, str(tmp_path / "gone.sock")).home()
    assert "pairing" not in home and home["apps"][0]["id"] == "es-de"


def test_home_does_not_wait_for_a_silent_socket(tmp_path):
    # A socket that accepts and never answers: the poll has to keep moving.
    path = tmp_path / "silent.sock"
    silent = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    silent.bind(str(path))
    silent.listen()
    try:
        with pytest.raises(server.ShellError, match="not reachable"):
            server.PairSocket({"PAIR_SOCKET": str(path)}, timeout=0.05).pending()
    finally:
        silent.close()


def test_api_home_includes_pairing(pair_http):
    url, state = pair_http
    state["reply"] = lambda request: {"pending": [
        {"id": "a1b2c3d4", "name": "roth", "address": "203.0.113.5", "waiting_s": 1}]}
    status, _, body = get(url + "/api/home")
    assert status == 200 and json.loads(body)["pairing"][0]["id"] == "a1b2c3d4"


@pytest.mark.parametrize("body", [
    {"id": "a1b2c3d4", "pin": "12a4"},
    {"id": "a1b2c3d4", "pin": "123"},
    {"id": "a1b2c3d4", "pin": "12345"},
    {"id": "a1b2c3d4", "pin": 1234},
    {"id": "a1b2c3d4"},
    {"pin": "1234"},
    {"id": "", "pin": "1234"},
])
def test_pair_refuses_a_pin_that_is_not_four_digits(pair_http, body):
    url, state = pair_http
    status, answer = post(url + "/api/pair", body)
    assert status == 400 and "pin" in answer["error"]
    # Refused before the socket: the PIN never leaves the shell.
    assert state["requests"] == []


def test_pair_forwards_the_pin(pair_http):
    url, state = pair_http
    assert post(url + "/api/pair", {"id": "a1b2c3d4", "pin": "1234"}) == (200, {"ok": True})
    assert state["requests"] == [{"op": "pin", "id": "a1b2c3d4", "pin": "1234"}]


def test_pair_shows_the_servers_error_answer(pair_http):
    # The device gave up while the card was open: the text is for the couch.
    url, state = pair_http
    state["reply"] = lambda request: {"error": "no longer waiting"}
    assert post(url + "/api/pair", {"id": "a1b2c3d4", "pin": "1234"}) == (409, {"error": "no longer waiting"})


def test_pair_without_the_socket_is_an_error_for_the_card(pair_http, tmp_path):
    url, _ = pair_http
    srv = server.make_server(pair_shell({"url": url}, str(tmp_path / "gone.sock")), tmp_path, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        status, answer = post(f"http://127.0.0.1:{srv.server_address[1]}/api/pair",
                              {"id": "a1b2c3d4", "pin": "1234"})
        assert status == 409 and "not running" in answer["error"]
    finally:
        srv.shutdown()
        srv.server_close()


# --- shared screens (M6c step 3) ----------------------------------------------

@pytest.fixture
def shell_url(runner_api, tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    srv = server.make_server(runner_shell(runner_api), web, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_settings_reach_the_runner(shell_url, runner_api):
    runner_api["replies"][("POST", "/settings")] = (200, {"joinable": False})
    assert post(shell_url + "/api/settings", {"joinable": False}) == (200, {"joinable": False})
    assert runner_api["posts"] == [("/settings", {"joinable": False})]


def test_settings_refusals_map_to_400(shell_url, runner_api):
    runner_api["replies"][("POST", "/settings")] = (503, {"error": "cannot save the setting"})
    assert post(shell_url + "/api/settings", {"joinable": True}) == (400, {"error": "cannot save the setting"})
    for body in ({"joinable": "no"}, {"joinable": 1}, {"nope": 1}, "x"):
        assert post(shell_url + "/api/settings", body)[0] == 400
    assert runner_api["posts"] == [("/settings", {"joinable": True})]


def test_the_shared_route_is_gone(shell_url, runner_api):
    # ADR 0027: no Home on / Quit on items, so no /api/shared.
    assert post(shell_url + "/api/shared", {"screen": "tv", "action": "home"})[0] == 404
    assert runner_api["posts"] == []


def test_launch_passes_own(shell_url, runner_api):
    assert post(shell_url + "/api/launch", {"app_id": "plex", "own": True})[0] == 200
    assert post(shell_url + "/api/launch", {"app_id": "plex"})[0] == 200
    assert runner_api["posts"] == [("/launch", {"app_id": "plex", "confirm_stop": False, "own": True}),
                                   ("/launch", {"app_id": "plex", "confirm_stop": False})]


def test_busy_409_is_relayed_unchanged(shell_url, runner_api):
    reply = {"error": "Plex runs on the TV", "busy": {"screen": "tv", "title": "Plex", "join": True, "own": False}}
    runner_api["replies"][("POST", "/launch")] = (409, reply)
    assert post(shell_url + "/api/launch", {"app_id": "plex"}) == (409, reply)


def test_launch_409_without_busy_stays_400(shell_url, runner_api):
    runner_api["replies"][("POST", "/launch")] = (409, {"error": "something else"})
    assert post(shell_url + "/api/launch", {"app_id": "plex"}) == (400, {"error": "something else"})


# --- the store (M7a) ----------------------------------------------------------

STORE = {"apps": [
    {"id": "plex", "title": "Plex", "icon": "icons/plex.png", "about": "Your films",
     "kind": "watch", "size": 2 * 1024**3, "state": "install", "progress": None, "error": None},
    {"id": "es-de", "title": "EmulationStation", "icon": "icons/es-de.svg", "about": "Retro games",
     "kind": "play", "size": 6 * 1024**3, "state": "installing",
     "progress": {"stage": "app", "step": 3, "steps": 9, "line": "RUN dnf install -y x"}, "error": None},
]}


def test_store_passes_the_catalogue_through(runner_api):
    runner_api["replies"][("GET", "/store")] = (200, STORE)
    assert runner_shell(runner_api).store() == STORE


def test_store_over_http(http, runner_api):
    runner_api["replies"][("GET", "/store")] = (200, STORE)
    status, _, body = get(http + "/api/store")
    assert status == 200 and json.loads(body) == STORE


def test_store_install_queues_and_answers_202(http, runner_api):
    runner_api["replies"][("POST", "/store/install")] = (202, {"queued": "plex"})
    assert post(http + "/api/store/install", {"app_id": "plex"}) == (202, {"queued": "plex"})
    assert runner_api["posts"] == [("/store/install", {"app_id": "plex"})]


def test_store_install_shows_the_disk_refusal(http, runner_api):
    # 507's text is written for the couch: it must reach the page unchanged.
    refusal = {"error": "not enough disk space: Plex needs about 2 GB, 1 GB free"}
    runner_api["replies"][("POST", "/store/install")] = (507, refusal)
    assert post(http + "/api/store/install", {"app_id": "plex"}) == (507, refusal)


def test_store_remove_passes_through(http, runner_api):
    runner_api["replies"][("POST", "/store/remove")] = (200, {"removed": "plex"})
    assert post(http + "/api/store/remove", {"app_id": "plex"}) == (200, {"removed": "plex"})
    assert runner_api["posts"] == [("/store/remove", {"app_id": "plex"})]


def test_store_remove_shows_why_not(http, runner_api):
    # 409 while it runs on a screen or installs; the page says it as it is.
    refusal = {"error": "Plex is running on the TV: stop it first"}
    runner_api["replies"][("POST", "/store/remove")] = (409, refusal)
    assert post(http + "/api/store/remove", {"app_id": "plex"}) == (409, refusal)


def test_store_relays_any_runners_code_and_body(http, runner_api):
    # The brief says pass code and body through: a 400's text, a 503 (docker
    # down), and any other status the runner answers must arrive as sent.
    runner_api["replies"][("POST", "/store/install")] = (400, {"error": "es-de cannot build"})
    assert post(http + "/api/store/install", {"app_id": "es-de"}) == (400, {"error": "es-de cannot build"})
    runner_api["replies"][("POST", "/store/remove")] = (503, {"error": "docker is not reachable"})
    assert post(http + "/api/store/remove", {"app_id": "plex"}) == (503, {"error": "docker is not reachable"})
    runner_api["replies"][("GET", "/store")] = (503, {"error": "docker is not reachable"})
    assert get(http + "/api/store")[0] == 503
    assert json.loads(get(http + "/api/store")[2]) == {"error": "docker is not reachable"}


@pytest.mark.parametrize("path", ["/api/store/install", "/api/store/remove"])
@pytest.mark.parametrize("body", [{}, {"app_id": ""}, {"app_id": None}, "not an object"])
def test_store_needs_an_app_id(http, runner_api, path, body):
    assert post(http + path, body)[0] == 400
    assert runner_api["posts"] == []


DEVICE = "d0123456789ab"


def test_device_shell_store_uses_its_screen_paths(runner_api, tmp_path):
    # A device's shell has RUNNER_URL with its own screen prefix (M6a), so the
    # household's store is the same page on its screen.
    web = tmp_path / "web"
    web.mkdir()
    device_shell = server.RunnerShell({"RUNNER_URL": runner_api["url"] + "/screens/" + DEVICE})
    srv = server.make_server(device_shell, web, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    prefix = f"/screens/{DEVICE}"
    try:
        runner_api["replies"][("GET", prefix + "/store")] = (200, STORE)
        assert get(url + "/api/store")[2] == json.dumps(STORE).encode()
        runner_api["replies"][("POST", prefix + "/store/install")] = (202, {"queued": "plex"})
        assert post(url + "/api/store/install", {"app_id": "plex"}) == (202, {"queued": "plex"})
        refusal = {"error": "EmulationStation is installing"}
        runner_api["replies"][("POST", prefix + "/store/remove")] = (409, refusal)
        assert post(url + "/api/store/remove", {"app_id": "es-de"}) == (409, refusal)
        assert runner_api["posts"] == [(prefix + "/store/install", {"app_id": "plex"}),
                                       (prefix + "/store/remove", {"app_id": "es-de"})]
        runner_api["replies"][("GET", prefix + "/store")] = (404, {"error": "no such screen"})
        assert get(url + "/api/store")[0] == 404
        assert json.loads(get(url + "/api/store")[2]) == {"error": "no such screen"}
        runner_api["replies"][("POST", prefix + "/store/install")] = (503, {"error": "screen not ready"})
        assert post(url + "/api/store/install", {"app_id": "plex"}) == (503, {"error": "screen not ready"})
    finally:
        srv.shutdown()
        srv.server_close()


# --- the household and the wizard (M7c) -----------------------------------------

HOUSEHOLD = {"wizard": True, "web_port": 8970,
             "watch": [{"id": "plex", "title": "Plex", "icon": "i.svg", "about": "a", "size": 1}],
             "play": []}


def test_household_passes_the_state_through(http, runner_api):
    runner_api["replies"][("GET", "/household")] = (200, HOUSEHOLD)
    status, _, body = get(http + "/api/household")
    assert status == 200 and json.loads(body) == HOUSEHOLD


def test_household_relays_the_runners_refusal(http, runner_api):
    runner_api["replies"][("GET", "/household")] = (404, {"error": "no such screen"})
    status, _, body = get(http + "/api/household")
    assert status == 404 and json.loads(body) == {"error": "no such screen"}


def test_the_code_is_forwarded_and_its_answer_relayed(http, runner_api):
    code = {"code": "123456", "expires_in": 42, "address": "http://couch.lan:8970",
            "last_login": 0}
    runner_api["replies"][("POST", "/household/code")] = (200, code)
    assert post(http + "/api/household/code", {}) == (200, code)
    assert runner_api["posts"] == [("/household/code", {})]
    # A refusal keeps the runner's status and words (the card shows them).
    runner_api["replies"][("POST", "/household/code")] = (400, {"error": "no such screen"})
    assert post(http + "/api/household/code", {}) == (400, {"error": "no such screen"})


def test_the_cards_last_poll_says_what_it_had_seen(http, runner_api):
    # A poll after a sign-in must not reopen the used code's window (ADR 0031):
    # the card sends the last sign-in it knew of, and only that travels on.
    runner_api["replies"][("POST", "/household/code")] = (
        200, {"code": "123456", "expires_in": 30, "address": None, "last_login": 1700000000})
    assert post(http + "/api/household/code", {"last_login": 1699999990})[0] == 200
    assert runner_api["posts"] == [("/household/code", {"last_login": 1699999990})]
    # Anything that is not a number is not sent; a fresh card opens a window.
    for junk in (None, True, "soon"):
        assert post(http + "/api/household/code", {"last_login": junk})[0] == 200
    assert runner_api["posts"][1:] == [("/household/code", {})] * 3


def test_sign_out_is_forwarded(http, runner_api):
    runner_api["replies"][("POST", "/household/signout")] = (200, {})
    assert post(http + "/api/household/signout", {}) == (200, {})
    assert runner_api["posts"] == [("/household/signout", {})]


def test_household_wizard_forwarded_with_runner_codes(http, runner_api):
    runner_api["replies"][("POST", "/household/wizard")] = (200, {"queued": ["plex"]})
    body = {"apps": ["plex"]}
    assert post(http + "/api/household/wizard", body) == (200, {"queued": ["plex"]})
    assert runner_api["posts"] == [("/household/wizard", body)]
    runner_api["replies"][("POST", "/household/wizard")] = (409, {"error": "the wizard is already done"})
    assert post(http + "/api/household/wizard", body) == (409, {"error": "the wizard is already done"})


@pytest.mark.parametrize("body", [{"apps": "plex"}, {"apps": [1]}, {}, "junk"])
def test_household_wizard_bad_bodies_never_reach_the_runner(http, runner_api, body):
    assert post(http + "/api/household/wizard", body)[0] == 400
    assert runner_api["posts"] == []


def test_the_wizard_sends_the_picks_only(http, runner_api):
    # ADR 0031: a page from before the sign-in code may still send a password;
    # it is dropped here, never forwarded and never stored.
    runner_api["replies"][("POST", "/household/wizard")] = (200, {"queued": []})
    assert post(http + "/api/household/wizard",
                {"apps": [], "password": "acid acorn acre"}) == (200, {"queued": []})
    assert runner_api["posts"] == [("/household/wizard", {"apps": []})]


def test_a_code_is_never_logged(http, runner_api, capsys):
    runner_api["replies"][("POST", "/household/code")] = (
        200, {"code": "864203", "expires_in": 30, "address": None})
    post(http + "/api/household/code", {})
    err = capsys.readouterr()
    assert "864203" not in err.out + err.err


# --- devices and the household settings (ADR 0029) ---------------------------

def test_pair_forwards_the_picked_name(pair_http):
    url, state = pair_http
    assert post(url + "/api/pair", {"id": "a1b2c3d4", "pin": "1234", "name": "Phone"}) == (200, {"ok": True})
    assert state["requests"] == [{"op": "pin", "id": "a1b2c3d4", "pin": "1234", "name": "Phone"}]
    # A name that is not text is dropped, never sent: the server keeps the DNS name.
    assert post(url + "/api/pair", {"id": "a1b2c3d4", "pin": "1234", "name": 7}) == (200, {"ok": True})
    assert state["requests"][1] == {"op": "pin", "id": "a1b2c3d4", "pin": "1234"}


def test_devices_are_listed_through_the_pair_socket(pair_http):
    url, state = pair_http
    state["reply"] = lambda request: {"devices": [
        {"id": "d0123456789ab", "name": "Handheld"}, {"id": "d000000000001", "name": "Phone"}]}
    assert get(url + "/api/devices")[0] == 200
    body = json.loads(get(url + "/api/devices")[2])
    assert body["devices"] == [{"id": "d0123456789ab", "name": "Handheld"},
                               {"id": "d000000000001", "name": "Phone"}]
    assert state["requests"][0] == {"op": "devices"}


@pytest.mark.parametrize("path,body,expected", [
    ("/api/devices/rename", {"id": "d0123456789ab", "name": "Phone"},
     {"op": "rename", "id": "d0123456789ab", "name": "Phone"}),
    ("/api/devices/forget", {"id": "d0123456789ab"}, {"op": "forget", "id": "d0123456789ab"}),
])
def test_a_rename_and_a_forget_reach_the_server(pair_http, path, body, expected):
    url, state = pair_http
    assert post(url + path, body) == (200, {"ok": True})
    assert state["requests"] == [expected]


@pytest.mark.parametrize("path,body", [
    ("/api/devices/rename", {"id": "d0123456789ab"}),
    ("/api/devices/rename", {"id": "d0123456789ab", "name": "  "}),
    ("/api/devices/rename", {"id": "d0123456789ab", "name": 7}),
    ("/api/devices/rename", {"name": "Phone"}),
    ("/api/devices/forget", {}),
    ("/api/devices/forget", {"id": ""}),
])
def test_a_rename_or_forget_without_an_id_is_refused_before_the_socket(pair_http, path, body):
    url, state = pair_http
    assert post(url + path, body)[0] == 400
    assert state["requests"] == []


def test_a_refused_rename_shows_the_servers_sentence(pair_http):
    url, state = pair_http
    state["reply"] = lambda request: {"error": "no such device"}
    assert post(url + "/api/devices/forget", {"id": "d0123456789ab"}) == (409, {"error": "no such device"})


@pytest.mark.parametrize("body", [
    {"group_by_kind": True}, {"clock": "12h"}, {"group_by_kind": False, "clock": "24h"},
    {"picture_size": "3840x2160"},
])
def test_the_household_settings_reach_the_runner(shell_url, runner_api, body):
    runner_api["replies"][("POST", "/settings")] = (200, {"settings": {"group_by_kind": True, "clock": "12h"}})
    assert post(shell_url + "/api/settings", body) == (200, {"settings": {"group_by_kind": True, "clock": "12h"}})
    assert runner_api["posts"] == [("/settings", body)]


@pytest.mark.parametrize("body", [
    {"clock": "13h"}, {"clock": 12}, {"group_by_kind": "yes"}, {"group_by_kind": 1}, {},
    {"picture_size": 2160}, {"picture_size": None},
])
def test_a_household_setting_that_is_not_a_value_is_refused(shell_url, runner_api, body):
    assert post(shell_url + "/api/settings", body)[0] == 400
    assert runner_api["posts"] == []


def test_icon_route_relays_the_runners_bytes_and_type(http):
    assert get(http + "/api/store/icon/plex") == (200, "image/svg+xml", b"<svg/>")


def test_icon_route_is_404_for_an_id_the_index_does_not_list(http):
    assert get(http + "/api/store/icon/nope")[0] == 404
    # The id is matched, never used as a path.
    assert get(http + "/api/store/icon/..%2F..%2Fetc%2Fpasswd")[0] == 404


def test_notify_reaches_the_runner_as_a_toast(http, runner_api):
    # The page's own news goes to the pill (ADR 0033) through the runner.
    runner_api["replies"][("POST", "/notify")] = (200, {"shown": True})
    assert post(http + "/api/notify", {"text": " Signed in ", "seconds": 4}) == (200, {"shown": True})
    assert runner_api["posts"][-1] == ("/notify", {"op": "toast", "text": "Signed in", "seconds": 4.0})
    assert post(http + "/api/notify", {"text": ""})[0] == 400
    assert post(http + "/api/notify", {"text": "Hi", "seconds": 61})[0] == 400


# --- Bluetooth (ADR 0038) -------------------------------------------------------

def test_bluetooth_list_and_ops_reach_the_runner(shell_url, runner_api):
    listing = {"available": True, "problem": None, "scanning": True, "devices": []}
    runner_api["replies"][("GET", "/bluetooth")] = (200, listing)
    runner_api["replies"][("POST", "/bluetooth")] = (200, listing)
    status, _, body = get(shell_url + "/api/bluetooth")
    assert status == 200 and json.loads(body) == listing
    assert post(shell_url + "/api/bluetooth", {"op": "scan", "address": "ignored"}) == (200, listing)
    assert post(shell_url + "/api/bluetooth", {"op": "pair", "address": "AA:BB:CC:DD:EE:01"}) == (200, listing)
    assert post(shell_url + "/api/bluetooth", {"op": "forget", "address": "AA:BB:CC:DD:EE:01"}) == (200, listing)
    assert runner_api["posts"] == [
        ("/bluetooth", {"op": "scan"}),
        ("/bluetooth", {"op": "pair", "address": "AA:BB:CC:DD:EE:01"}),
        ("/bluetooth", {"op": "forget", "address": "AA:BB:CC:DD:EE:01"}),
    ]


def test_bluetooth_refusals(shell_url, runner_api):
    for body in ({"op": "pair"}, {"op": "forget", "address": 5}, {"op": "nope"}, "x"):
        assert post(shell_url + "/api/bluetooth", body)[0] == 400
    assert runner_api["posts"] == []
    # The runner's own refusal comes back with its status and words.
    runner_api["replies"][("POST", "/bluetooth")] = (409, {"error": "Bluetooth would not forget it"})
    assert post(shell_url + "/api/bluetooth", {"op": "forget", "address": "AA:BB:CC:DD:EE:01"}) == (
        409, {"error": "Bluetooth would not forget it"})
