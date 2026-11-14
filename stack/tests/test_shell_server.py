import json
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
