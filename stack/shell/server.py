#!/usr/bin/env python3
"""Couchdogs shell backend (ADR 0007).

Serves the home screen page and a small JSON API to the kiosk browser on
127.0.0.1. Two backends:

- Wolf (default, the `tv` profile): the only part of the shell that talks to
  Wolf's API socket, and it passes on only what the page needs: Wolf's
  session list holds the stream's encryption keys. Launching works like Wolf
  UI: create a lobby for the app (or find the one already running) and move
  this Moonlight session into it.
- Runner (SHELL_BACKEND=runner, the `screen` profile, ADR 0013): passes the
  page's calls to the runner's internal API at RUNNER_URL.

  GET  /api/home                            {"apps": [{id, title, icon, running, ...}], "errors"?: [...]}
  POST /api/launch {app_id, confirm_stop?}  Wolf: {"ok": true}; runner: {"started"} |
                                            {"front"} | {"needs_stop": [ids]} (ask, then
                                            send again with confirm_stop: true)
  POST /api/stop   {app_id}                 {"ok": true} or the runner's apps
"""
import http.client
import json
import mimetypes
import os
import socket
import sys
import traceback
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WOLF_TIMEOUT = 10  # a lobby join waits up to 2 s inside Wolf
# Wolf answers lobbies/create once the lobby's display is up and gives up
# after 20 s; wait longer so Wolf's own error reaches the page.
CREATE_TIMEOUT = 30
RUNNER_TIMEOUT = 10
# A launch may stop older apps (15 s grace each) and pull an image first.
RUNNER_ACTION_TIMEOUT = 900
# Python's table has no font types; the brand font is .ttf.
mimetypes.add_type("font/ttf", ".ttf")


class ShellError(Exception):
    pass


def _web_icon(path) -> str:
    # Wolf also allows a file path inside its own container, which the
    # browser cannot load; those tiles show the title only.
    path = path or ""
    return path if path.startswith(("https://", "http://")) else ""


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


class Shell:
    def __init__(self, env: dict):
        self.socket = env.get("WOLF_SOCKET_PATH", "/var/run/wolf/wolf.sock")
        self.session = env.get("WOLF_SESSION_ID", "")
        self.profile = env.get("SHELL_PROFILE", "user")
        # Set by Wolf in every app container; Wolf UI passes it on the same way.
        self.buffer_caps = env.get("WOLF_VIDEO_BUFFER_CAPS", "")

    def _wolf(self, method: str, path: str, body: dict | None = None, timeout: float | None = None) -> dict:
        conn = _UnixConnection(self.socket, timeout or WOLF_TIMEOUT)
        try:
            data = json.dumps(body).encode() if body is not None else None
            headers = {"Content-Type": "application/json"} if data else {}
            conn.request(method, f"/api/v1/{path}", body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        except OSError as e:
            raise ShellError(f"Wolf is not reachable ({e.__class__.__name__})") from e
        finally:
            conn.close()
        try:
            reply = json.loads(raw)
        except ValueError:
            raise ShellError(f"Wolf answered {resp.status} without JSON") from None
        if resp.status != 200 or not reply.get("success", False):
            raise ShellError(f"Wolf refused {path}: {reply.get('error', resp.status)}")
        return reply

    def _apps(self) -> list[dict]:
        for profile in self._wolf("GET", "profiles")["profiles"]:
            if profile.get("id") == self.profile:
                return profile.get("apps", [])
        raise ShellError(f"Wolf has no profile {self.profile!r}")

    def _app(self, app_id: str) -> dict:
        for app in self._apps():
            if str(app.get("id")) == str(app_id):
                return app
        raise ShellError(f"no app {app_id!r}")

    def _lobbies(self) -> dict[str, str]:
        # Like Wolf UI: an app is running if this profile has a lobby named
        # after it. Title -> lobby id. (The create request says profile_id;
        # the lobby list says started_by_profile_id.)
        return {lb["name"]: lb["id"] for lb in self._wolf("GET", "lobbies")["lobbies"]
                if lb.get("started_by_profile_id") == self.profile}

    def home(self) -> dict:
        running = self._lobbies()
        return {"apps": [{"id": str(a["id"]), "title": a["title"],
                          "icon": _web_icon(a.get("icon_png_path")),
                          "running": a["title"] in running}
                         for a in self._apps()]}

    def _join(self, lobby_id: str) -> None:
        if not self.session.isdigit():
            raise ShellError("no Moonlight session (WOLF_SESSION_ID unset)")
        # A string, as Wolf UI sends it: Wolf parses this 64-bit id from text.
        self._wolf("POST", "lobbies/join", {"lobby_id": lobby_id, "moonlight_session_id": self.session})

    def launch(self, app_id: str, confirm_stop: bool = False) -> dict:
        # confirm_stop is for the runner: Wolf has no memory budget to ask about.
        app = self._app(app_id)
        lobby = self._lobbies().get(app["title"])
        if lobby is None:
            lobby = self._create(app)
        self._join(lobby)
        return {"ok": True}

    def _create(self, app: dict) -> str:
        if not self.buffer_caps:
            # Wolf would accept the lobby, fail to parse its video pipeline and
            # leave a lobby with no display.
            raise ShellError("WOLF_VIDEO_BUFFER_CAPS unset, cannot start an app")
        session = next((s for s in self._wolf("GET", "sessions")["sessions"]
                        if str(s.get("client_id")) == self.session), None)
        if session is None:
            raise ShellError("this Moonlight session is not known to Wolf")
        runner = app["runner"]
        render = app.get("render_node", "")
        req = {
            "profile_id": self.profile,
            "name": app["title"],
            "icon_png_path": app.get("icon_png_path") or "",
            # Shared so the handheld can join the TV's game; kept when the TV
            # leaves so a stream restart comes back to the same game.
            "multi_user": True,
            "stop_when_everyone_leaves": False,
            "runner_state_folder": f"profile-data/{self.profile}/{runner['name']}",
            "runner": runner,
            "video_settings": {
                "width": session["video_width"],
                "height": session["video_height"],
                "refresh_rate": session["video_refresh_rate"],
                "wayland_render_node": render,
                "runner_render_node": render,
                "video_producer_buffer_caps": self.buffer_caps,
            },
            "audio_settings": {"channel_count": session["audio_channel_count"]},
            "client_settings": session["client_settings"],
        }
        return self._wolf("POST", "lobbies/create", req, timeout=CREATE_TIMEOUT)["lobby_id"]

    def stop(self, app_id: str) -> dict:
        app = self._app(app_id)
        lobby = self._lobbies().get(app["title"])
        if lobby is None:
            raise ShellError(f"{app['title']} is not running")
        self._wolf("POST", "lobbies/stop", {"lobby_id": lobby})
        return {"ok": True}


class RunnerShell:
    """The page's calls, passed to the runner's internal API."""

    def __init__(self, env: dict):
        self.url = (env.get("RUNNER_URL") or "http://runner:8980").rstrip("/")

    def _runner(self, method: str, path: str, body: dict | None = None,
                timeout: float = RUNNER_TIMEOUT) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            # The runner's 400s carry a message for the couch.
            try:
                message = json.loads(e.read()).get("error")
            except (ValueError, AttributeError):
                message = None
            raise ShellError(message or f"runner answered {e.code}") from None
        except OSError as e:
            raise ShellError(f"runner is not reachable ({e.__class__.__name__})") from None

    def home(self) -> dict:
        return self._runner("GET", "/home")

    def launch(self, app_id: str, confirm_stop: bool = False) -> dict:
        return self._runner("POST", "/launch", {"app_id": app_id, "confirm_stop": confirm_stop},
                            timeout=RUNNER_ACTION_TIMEOUT)

    def stop(self, app_id: str) -> dict:
        return self._runner("POST", "/stop", {"app_id": app_id}, timeout=RUNNER_ACTION_TIMEOUT)


def make_backend(env: dict) -> "Shell | RunnerShell":
    backend = env.get("SHELL_BACKEND") or "wolf"
    if backend == "runner":
        return RunnerShell(env)
    if backend != "wolf":
        print(f"shell: SHELL_BACKEND={backend!r} unknown, using wolf", file=sys.stderr, flush=True)
    return Shell(env)


def make_server(shell: "Shell | RunnerShell", web: Path, host: str, port: int) -> ThreadingHTTPServer:
    root = Path(web).resolve()

    class Handler(BaseHTTPRequestHandler):
        def send(self, code: int, data: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def reply(self, code: int, body: dict) -> None:
            self.send(code, json.dumps(body).encode(), "application/json")

        def api(self, call) -> None:
            try:
                self.reply(200, call())
            except ShellError as e:
                self.reply(400, {"error": str(e)})
            except Exception as e:  # an unexpected Wolf reply; the page must still hear about it
                traceback.print_exc()
                self.reply(500, {"error": f"internal error ({e.__class__.__name__}), see the shell log"})

        def do_GET(self):
            path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
            if path == "/api/home":
                return self.api(shell.home)
            try:
                file = (root / path.lstrip("/")).resolve()
                if file.is_dir():
                    file = file / "index.html"
                found = file.is_relative_to(root) and file.is_file()
            except (OSError, ValueError):  # e.g. a NUL in the path
                found = False
            if not found:
                return self.send(404, b"not found", "text/plain")
            ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            self.send(200, file.read_bytes(), ctype)

        def do_POST(self):
            if self.path not in ("/api/launch", "/api/stop"):
                return self.reply(404, {"error": "not found"})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                app_id = str(body["app_id"])
            except (ValueError, TypeError, KeyError):
                return self.reply(400, {"error": "expected {\"app_id\": ...}"})
            if self.path == "/api/stop":
                return self.api(lambda: shell.stop(app_id))
            confirm = body.get("confirm_stop") is True
            self.api(lambda: shell.launch(app_id, confirm_stop=confirm))

        def log_message(self, fmt, *args):
            print(f"shell: {self.command} {self.path.split('?')[0]}", file=sys.stderr, flush=True)

    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    env = dict(os.environ)
    web = Path(env.get("SHELL_WEB", Path(__file__).parent / "web"))
    port = int(env.get("SHELL_PORT", "8970"))
    srv = make_server(make_backend(env), web, "127.0.0.1", port)
    print(f"shell: serving {web} on 127.0.0.1:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
