import json
import socketserver
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import STACK

sys.path.insert(0, str(STACK / "shell"))
import server  # noqa: E402

SESSION = "8822670507854672296"
RUNNER = {
    "type": "docker", "name": "WolfES-DE", "image": "ghcr.io/games-on-whales/es-de:edge",
    "mounts": [], "env": ["RUN_GAMESCOPE=1"], "devices": [], "ports": [], "base_create_json": "{}",
}


def wolf_state():
    return {
        "profiles": [
            {"id": "moonlight-profile-id", "name": "Moonlight", "apps": []},
            {"id": "user", "name": "User", "icon_png_path": "", "apps": [
                {"id": "1", "title": "EmulationStation", "icon_png_path": "https://x/esde.png",
                 "render_node": "/dev/dri/renderD129", "runner": RUNNER,
                 "h264_gst_pipeline": "secret pipeline"},
                {"id": "2", "title": "Kodi", "icon_png_path": "", "render_node": "/dev/dri/renderD129",
                 "runner": dict(RUNNER, name="WolfKodi")},
            ]},
        ],
        "sessions": [{
            "client_id": SESSION, "aes_key": "SECRETKEY", "aes_iv": "SECRETIV", "client_ip": "10.0.0.9",
            "video_width": 1920, "video_height": 1080, "video_refresh_rate": 60,
            "audio_channel_count": 2, "app_id": "9",
            "client_settings": {"run_uid": 1000, "run_gid": 1000, "controllers_override": [],
                                "mouse_acceleration": 1.0, "v_scroll_acceleration": 1.0,
                                "h_scroll_acceleration": 1.0, "motion_controller_override": "AUTO"},
        }],
        "lobbies": [],
        "posts": [],
    }


class FakeWolf(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


@pytest.fixture
def wolf(tmp_path: Path):
    state = wolf_state()
    sock = tmp_path / "wolf.sock"

    class Handler(BaseHTTPRequestHandler):
        def reply(self, body):
            data = json.dumps(body).encode()
            self.send_response(200 if body.get("success", True) else 500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            key = self.path.removeprefix("/api/v1/")
            self.reply({"success": True, key: state[key]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            path = self.path.removeprefix("/api/v1/")
            state["posts"].append((path, body))
            if path == "lobbies/create":
                time.sleep(state.get("create_delay", 0))
                # Wolf's lobby list names the profile started_by_profile_id.
                lobby = {"id": "L1", "name": body["name"], "started_by_profile_id": body["profile_id"],
                         "multi_user": body["multi_user"], "connected_sessions": []}
                state["lobbies"].append(lobby)
                self.reply({"success": True, "lobby_id": "L1"})
            else:
                self.reply({"success": True})

        def log_message(self, *a):
            pass

    srv = FakeWolf(str(sock), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state["sock"] = str(sock)
    yield state
    srv.shutdown()
    srv.server_close()


CAPS = "video/x-raw(memory:DMABuf)"


def shell(wolf, **env) -> server.Shell:
    return server.Shell({"WOLF_SOCKET_PATH": wolf["sock"], "WOLF_SESSION_ID": SESSION,
                         "WOLF_VIDEO_BUFFER_CAPS": CAPS, **env})


def test_home_lists_profile_apps(wolf):
    home = shell(wolf).home()
    assert [a["title"] for a in home["apps"]] == ["EmulationStation", "Kodi"]
    assert home["apps"][0] == {"id": "1", "title": "EmulationStation", "icon": "https://x/esde.png",
                               "running": False}


def test_home_drops_local_icon_paths(wolf):
    wolf["profiles"][1]["apps"][1]["icon_png_path"] = "/etc/wolf/cfg/kodi.png"
    assert shell(wolf).home()["apps"][1]["icon"] == ""


def test_home_marks_running_app(wolf):
    wolf["lobbies"].append({"id": "L7", "name": "Kodi", "started_by_profile_id": "user", "connected_sessions": []})
    home = shell(wolf).home()
    assert [a["running"] for a in home["apps"]] == [False, True]


def test_home_ignores_lobby_of_other_profile(wolf):
    wolf["lobbies"].append({"id": "L7", "name": "Kodi", "started_by_profile_id": "someone", "connected_sessions": []})
    assert not any(a["running"] for a in shell(wolf).home()["apps"])


def test_home_leaks_nothing_from_wolf(wolf):
    text = json.dumps(shell(wolf).home())
    for secret in ("SECRETKEY", "SECRETIV", "secret pipeline", "base_create_json", "10.0.0.9"):
        assert secret not in text


def test_launch_creates_lobby_then_joins(wolf):
    assert shell(wolf).launch("1") == {"ok": True}
    (p1, create), (p2, join) = wolf["posts"]
    assert p1 == "lobbies/create"
    assert create["profile_id"] == "user"
    assert create["name"] == "EmulationStation"
    assert create["icon_png_path"] == "https://x/esde.png"
    assert create["runner"] == RUNNER
    assert create["runner_state_folder"] == "profile-data/user/WolfES-DE"
    # Shared and kept: the handheld can join the TV's game, and a TV restart resumes it.
    assert create["multi_user"] is True
    assert create["stop_when_everyone_leaves"] is False
    assert create["video_settings"] == {
        "width": 1920, "height": 1080, "refresh_rate": 60,
        "wayland_render_node": "/dev/dri/renderD129", "runner_render_node": "/dev/dri/renderD129",
        "video_producer_buffer_caps": CAPS,
    }
    assert create["audio_settings"] == {"channel_count": 2}
    assert create["client_settings"]["run_uid"] == 1000
    assert p2 == "lobbies/join"
    assert join == {"lobby_id": "L1", "moonlight_session_id": SESSION}


def test_launch_running_app_joins_it(wolf):
    wolf["lobbies"].append({"id": "L7", "name": "Kodi", "started_by_profile_id": "user", "connected_sessions": []})
    shell(wolf).launch("2")
    assert wolf["posts"] == [("lobbies/join", {"lobby_id": "L7", "moonlight_session_id": SESSION})]


def test_launched_app_shows_running(wolf):
    s = shell(wolf)
    s.launch("1")
    assert s.home()["apps"][0]["running"] is True
    # A second press joins the same lobby instead of starting another copy.
    s.launch("1")
    assert [p for p, _ in wolf["posts"]] == ["lobbies/create", "lobbies/join", "lobbies/join"]


def test_slow_create_still_joins(wolf, monkeypatch):
    # Wolf may wait up to 20 s for the lobby's display before answering, so
    # create gets its own, longer timeout than the other calls.
    monkeypatch.setattr(server, "WOLF_TIMEOUT", 0.2)
    monkeypatch.setattr(server, "CREATE_TIMEOUT", 2)
    wolf["create_delay"] = 0.5
    assert shell(wolf).launch("1") == {"ok": True}
    assert [p for p, _ in wolf["posts"]] == ["lobbies/create", "lobbies/join"]


def test_launch_without_buffer_caps(wolf):
    # Seen on the host: with empty caps Wolf's video pipeline fails to parse
    # and the lobby is left without a display. Wolf sets this in every app.
    with pytest.raises(server.ShellError, match="WOLF_VIDEO_BUFFER_CAPS"):
        shell(wolf, WOLF_VIDEO_BUFFER_CAPS="").launch("1")
    assert wolf["posts"] == []


def test_launch_unknown_app(wolf):
    with pytest.raises(server.ShellError, match="no app"):
        shell(wolf).launch("99")
    assert wolf["posts"] == []


def test_launch_without_session(wolf):
    wolf["sessions"].clear()
    with pytest.raises(server.ShellError, match="session"):
        shell(wolf).launch("1")
    assert wolf["posts"] == []


def test_stop(wolf):
    wolf["lobbies"].append({"id": "L7", "name": "Kodi", "started_by_profile_id": "user", "connected_sessions": []})
    shell(wolf).stop("2")
    assert wolf["posts"] == [("lobbies/stop", {"lobby_id": "L7"})]


def test_stop_not_running(wolf):
    with pytest.raises(server.ShellError, match="not running"):
        shell(wolf).stop("2")


def test_other_profile(wolf):
    wolf["profiles"].append({"id": "kids", "name": "Kids", "apps": [
        {"id": "5", "title": "Kodi", "icon_png_path": "", "render_node": "x", "runner": RUNNER}]})
    assert [a["title"] for a in shell(wolf, SHELL_PROFILE="kids").home()["apps"]] == ["Kodi"]


def test_wolf_down(tmp_path):
    s = server.Shell({"WOLF_SOCKET_PATH": str(tmp_path / "none.sock"), "WOLF_SESSION_ID": SESSION})
    with pytest.raises(server.ShellError, match="Wolf"):
        s.home()


# --- over HTTP ---------------------------------------------------------------

@pytest.fixture
def http(wolf, tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<h1>home</h1>")
    (web / "brand").mkdir()
    (web / "brand" / "f.ttf").write_bytes(b"font")
    (web / "brand" / "i.svg").write_text("<svg/>")
    (tmp_path / "outside.txt").write_text("private")
    srv = server.make_server(shell(wolf), web, "127.0.0.1", 0)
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


def test_api_over_http(http, wolf):
    status, _, body = get(http + "/api/home")
    assert status == 200 and len(json.loads(body)["apps"]) == 2
    assert post(http + "/api/launch", {"app_id": "1"}) == (200, {"ok": True})
    status, body = post(http + "/api/launch", {"app_id": "99"})
    assert status == 400 and "no app" in body["error"]
    status, body = post(http + "/api/launch", "not an object")
    assert status == 400


def test_unexpected_error_is_reported(http, wolf):
    # An odd reply from Wolf must reach the page as an error, not a dropped
    # connection that looks like "Wolf is down".
    del wolf["sessions"][0]["video_width"]
    status, body = post(http + "/api/launch", {"app_id": "1"})
    assert status == 500 and "internal error" in body["error"]


def test_bad_path_is_not_found(http):
    status, _, _ = get(http + "/%00")
    assert status == 404


# --- runner backend (SHELL_BACKEND=runner) -------------------------------------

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


def test_backend_defaults_to_wolf():
    assert isinstance(server.make_backend({}), server.Shell)
    assert isinstance(server.make_backend({"SHELL_BACKEND": "wolf"}), server.Shell)
    assert isinstance(server.make_backend({"SHELL_BACKEND": "runner"}), server.RunnerShell)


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
