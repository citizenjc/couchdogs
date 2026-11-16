#!/usr/bin/env python3
"""Couchdogs shell backend (ADR 0010, 0013).

Serves the home screen page to the kiosk on 127.0.0.1 and passes the page's
calls to the runner's internal API at RUNNER_URL:

  GET  /api/home                            {"apps": [{id, title, icon, running, front, shown}],
                                            "errors"?: [...],
                                            "pairing"?: [{id, name, address}],
                                            "join"?: [{screen, title, front_title,
                                                       away_minutes}],
                                            "joined"?: screen|null}
  POST /api/launch {app_id, confirm_stop?}  {"started"} | {"front"} | {"needs_stop": [ids]}
                                            (ask, then send again with confirm_stop: true)
  POST /api/stop   {app_id}                 the runner's answer
  POST /api/home                            shell in front, apps keep running (the
                                            start card's Back); the runner's state
  POST /api/pair   {id, pin}                {"ok": true} | 409 {"error": text}
  POST /api/join   {screen}                 the runner's home state, now joined
  POST /api/settings {shared_control}       TV only: "everyone" | "starter" | "ask"
  POST /api/shared {screen, action}         "home" | "quit" on a screen offered to this home:
                                            200 done, 202 {"asked": true}, 403, 409
  POST /api/launch {.., own: true}          a second copy of an app that runs on
                                            another screen; a launch refused for
                                            that reason answers 409 {"error",
                                            "busy": {screen, title, join, own}}
                                            as the runner sent it

  GET  /api/store                           the catalogue, with each app's state,
                                            install progress and last error
  POST /api/store/install {app_id}          202 {"queued"}; any refusal or failure
                                            keeps the runner's status and body
                                            (507 no disk space, 400 cannot build,
                                            503 docker down)
  POST /api/store/remove  {app_id}          {"removed"}; 409 while it runs or
                                            installs, other codes as sent

  GET  /api/household                       first-run state (M7c): {password_set, wizard,
                                            watch, play, web_port, web_url?}
  POST /api/household/words {}              {"words": [three]}, nothing stored
  POST /api/household/password {password}   {} ; 400 for a password the runner refuses
  POST /api/household/wizard {apps, password}  {"queued": [ids]}; 409 once done
                                            All four go to the runner as sent, status
                                            and body back unchanged. There is no login
                                            here: the TV is in the room. The page treats
                                            any non-200 from GET as "no wizard".

A remote device's shell (M6c, ADR 0025) gets `join` and `joined` in its home:
the screens it can join (the TV and the other devices) and the one it has
joined. Joining shows the device that screen and makes its pad a player there;
Home on the pad brings it back. A screen opened as a test is never listed.

A device that asks the server to pair waits there for a PIN; the server lists it
on a Unix socket it shares with this container (M6b), because the shell cannot
reach the server's loopback port. PAIR_SOCKET names that socket (default
/run/couchdogs-pair/pair.sock); the page draws a PIN card from its list.
"""
import json
import mimetypes
import os
import re
import socket
import sys
import traceback
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUNNER_TIMEOUT = 10
# A launch may stop older apps (15 s grace each) and pull an image first.
RUNNER_ACTION_TIMEOUT = 900
# The pair socket answers from memory; a slow one costs the PIN card only, so
# the home poll waits no longer than this.
PAIR_TIMEOUT = 2
PAIR_SOCKET_DEFAULT = "/run/couchdogs-pair/pair.sock"
# Moonlight's PIN is four digits; the server checks it again.
PIN = re.compile(r"[0-9]{4}")
# Python's table has no font types; the brand font is .ttf.
mimetypes.add_type("font/ttf", ".ttf")


class ShellError(Exception):
    """Something to tell the couch. `code` and `body` are set only where the page
    must tell the runner's answer apart (a busy launch, a shared action's 403
    and 409); every other refusal reaches the page as a plain 400."""

    def __init__(self, message: str, code: int | None = None, body: dict | None = None):
        super().__init__(message)
        self.code = code
        self.body = body


class RunnerShell:
    """The page's calls, passed to the runner's internal API."""

    def __init__(self, env: dict):
        self.url = (env.get("RUNNER_URL") or "http://runner:8980").rstrip("/")
        self.pair = PairSocket(env)

    def _runner(self, method: str, path: str, body: dict | None = None,
                timeout: float = RUNNER_TIMEOUT, relay: tuple = (),
                relay_all: bool = False) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            # The runner's 400s carry a message for the couch.
            try:
                answer = json.loads(e.read())
                message = answer.get("error")
            except (ValueError, AttributeError):
                answer, message = None, None
            text = message or f"runner answered {e.code}"
            # A launch refused because the app runs on another screen carries
            # what the busy card offers; it must reach the page as sent.
            if e.code == 409 and isinstance(answer, dict) and isinstance(answer.get("busy"), dict):
                raise ShellError(text, 409, answer) from None
            if relay_all:
                # The store's answers go as the runner sent them: status and
                # body (the page reads "error"; other fields ride along).
                raise ShellError(text, e.code, answer if isinstance(answer, dict) else None) from None
            if e.code in relay:
                raise ShellError(text, e.code) from None
            raise ShellError(text) from None
        except OSError as e:
            raise ShellError(f"runner is not reachable ({e.__class__.__name__})") from None

    def home(self) -> dict:
        home = self._runner("GET", "/home")
        try:
            home["pairing"] = self.pair.pending()
        except ShellError:
            # No socket means the server is not running (or restarting). That
            # costs the PIN card, not the home screen, so the field is left out.
            pass
        return home

    def launch(self, app_id: str, confirm_stop: bool = False, own: bool = False) -> dict:
        body = {"app_id": app_id, "confirm_stop": confirm_stop}
        if own:
            body["own"] = True  # a second copy ("Start my own")
        return self._runner("POST", "/launch", body, timeout=RUNNER_ACTION_TIMEOUT)

    def settings(self, shared_control: str) -> dict:
        return self._runner("POST", "/settings", {"shared_control": shared_control})

    def shared(self, screen: str, action: str) -> dict:
        # 403 (not allowed, names the controller) and 409 (not a member, already
        # asking) mean different things to the person; the runner's 202 (asked)
        # arrives as a normal answer with "asked": true.
        return self._runner("POST", "/shared", {"screen": screen, "action": action}, relay=(403, 409))

    def stop(self, app_id: str) -> dict:
        return self._runner("POST", "/stop", {"app_id": app_id}, timeout=RUNNER_ACTION_TIMEOUT)

    def go_home(self) -> dict:
        return self._runner("POST", "/home", {})

    def join(self, screen: str) -> dict:
        """Join `screen` ("tv" or another device's): the runner's home, joined."""
        return self._runner("POST", "/join", {"screen": screen})

    def store(self) -> dict:
        return self._runner("GET", "/store", relay_all=True)

    def install(self, app_id: str) -> dict:
        # A build refused for no disk (507) or a recipe that cannot build (400)
        # carries text written for the couch: status and body go as sent.
        return self._runner("POST", "/store/install", {"app_id": app_id}, relay_all=True)

    def remove_app(self, app_id: str) -> dict:
        # 409 while the app runs on a screen or is installing; any other status
        # the runner answers (404, 503) reaches the page the same way.
        return self._runner("POST", "/store/remove", {"app_id": app_id}, relay_all=True)

    # The household (M7c): proxied 1:1. A password only ever travels in a body.
    def household(self) -> dict:
        return self._runner("GET", "/household", relay_all=True)

    def words(self) -> dict:
        return self._runner("POST", "/household/words", {}, relay_all=True)

    def set_password(self, password) -> dict:
        return self._runner("POST", "/household/password", {"password": password}, relay_all=True)

    def wizard(self, apps, password) -> dict:
        return self._runner("POST", "/household/wizard", {"apps": apps, "password": password},
                            relay_all=True, timeout=RUNNER_ACTION_TIMEOUT)


class PairSocket:
    """The page's PIN, passed to the server's pair socket (see pair_socket.hpp).

    One JSON line each way per connection; the server answers and closes.
    """

    def __init__(self, env: dict, timeout: float = PAIR_TIMEOUT):
        self.path = env.get("PAIR_SOCKET") or PAIR_SOCKET_DEFAULT
        self.timeout = timeout

    def _ask(self, request: dict) -> dict:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(self.timeout)
                sock.connect(self.path)
                sock.sendall(json.dumps(request).encode() + b"\n")
                line = b""
                while b"\n" not in line:
                    chunk = sock.recv(4096)
                    if not chunk:  # closed without a newline: take what came
                        break
                    line += chunk
        except FileNotFoundError:
            raise ShellError("the server is not running") from None
        except OSError as e:
            raise ShellError(f"the server is not reachable ({e.__class__.__name__})") from None
        try:
            answer = json.loads(line)
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise ShellError("the server answered something unexpected")
        return answer

    def pending(self) -> list[dict]:
        """Who waits for a PIN. Their PIN is never logged; neither is anything here."""
        answer = self._ask({"op": "list"})
        if answer.get("error"):
            raise ShellError(str(answer["error"]))
        pending = answer.get("pending")
        if not isinstance(pending, list):
            raise ShellError("the server answered something unexpected")
        # Only what the card draws; waiting_s is the server's business.
        return [{"id": str(p.get("id", "")), "name": str(p.get("name", "")),
                 "address": str(p.get("address", ""))}
                for p in pending if isinstance(p, dict)]

    def pin(self, id: str, pin: str) -> dict:
        answer = self._ask({"op": "pin", "id": id, "pin": pin})
        if answer.get("error"):
            raise ShellError(str(answer["error"]))
        return {"ok": True}


def _app_id(body) -> str | None:
    """The app id in a request body, or None when it is missing or junk."""
    app_id = body.get("app_id") if isinstance(body, dict) else None
    if not isinstance(app_id, (str, int)) or isinstance(app_id, bool) or app_id == "":
        return None
    return str(app_id)


def make_server(shell: RunnerShell, web: Path, host: str, port: int) -> ThreadingHTTPServer:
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

        def api(self, call, error_code: int = 400, code: int = 200) -> None:
            try:
                answer = call()
                asked = isinstance(answer, dict) and answer.get("asked") is True
                self.reply(202 if asked else code, answer)
            except ShellError as e:
                if e.body is not None:
                    self.reply(e.code, e.body)
                else:
                    self.reply(e.code or error_code, {"error": str(e)})
            except Exception as e:  # an unexpected reply; the page must still hear about it
                traceback.print_exc()
                self.reply(500, {"error": f"internal error ({e.__class__.__name__}), see the shell log"})

        def do_GET(self):
            path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
            if path == "/api/home":
                return self.api(shell.home)
            if path == "/api/store":
                return self.api(shell.store)
            if path == "/api/household":
                return self.api(shell.household)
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
            if self.path == "/api/home":  # no body needed
                return self.api(shell.go_home)
            if self.path not in ("/api/launch", "/api/stop", "/api/pair", "/api/join",
                             "/api/settings", "/api/shared",
                             "/api/store/install", "/api/store/remove",
                             "/api/household/words", "/api/household/password",
                             "/api/household/wizard"):
                return self.reply(404, {"error": "not found"})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            except ValueError:
                body = None
            if self.path == "/api/household/words":
                return self.api(shell.words)
            if self.path == "/api/household/password":
                password = body.get("password") if isinstance(body, dict) else None
                if not isinstance(password, str):
                    return self.reply(400, {"error": 'expected {"password": "..."}'})
                return self.api(lambda: shell.set_password(password))
            if self.path == "/api/household/wizard":
                apps = body.get("apps") if isinstance(body, dict) else None
                password = body.get("password") if isinstance(body, dict) else None
                if (not isinstance(apps, list) or not all(isinstance(a, str) for a in apps)
                        or not (password is None or isinstance(password, str))):
                    return self.reply(400, {"error": 'expected {"apps": [ids], "password": "..." | null}'})
                return self.api(lambda: shell.wizard(apps, password))
            if self.path == "/api/pair":
                id = body.get("id") if isinstance(body, dict) else None
                pin = body.get("pin") if isinstance(body, dict) else None
                # Checked before the socket is opened: a PIN the server would
                # refuse never leaves this container.
                if not isinstance(id, str) or not id or not isinstance(pin, str) or not PIN.fullmatch(pin):
                    return self.reply(400, {"error": 'expected {"id": "<id>", "pin": "1234"}'})
                # 409: the socket answered with an error the card shows as is.
                return self.api(lambda: shell.pair.pin(id, pin), error_code=409)
            if self.path == "/api/join":
                screen = body.get("screen") if isinstance(body, dict) else None
                if not isinstance(screen, str) or not screen:
                    return self.reply(400, {"error": 'expected {"screen": "tv"}'})
                return self.api(lambda: shell.join(screen))
            if self.path == "/api/settings":
                value = body.get("shared_control") if isinstance(body, dict) else None
                if not isinstance(value, str) or not value:
                    return self.reply(400, {"error": 'expected {"shared_control": "everyone"|"starter"|"ask"}'})
                return self.api(lambda: shell.settings(value))
            if self.path == "/api/shared":
                screen = body.get("screen") if isinstance(body, dict) else None
                action = body.get("action") if isinstance(body, dict) else None
                if not isinstance(screen, str) or not screen or action not in ("home", "quit"):
                    return self.reply(400, {"error": 'expected {"screen": "tv", "action": "home"|"quit"}'})
                return self.api(lambda: shell.shared(screen, action))
            if self.path in ("/api/store/install", "/api/store/remove"):
                app_id = _app_id(body)
                if app_id is None:
                    return self.reply(400, {"error": 'expected {"app_id": ...}'})
                # Install answers 202 even before the build starts.
                if self.path == "/api/store/install":
                    return self.api(lambda: shell.install(app_id), code=202)
                return self.api(lambda: shell.remove_app(app_id))
            try:
                app_id = str(body["app_id"])
            except (TypeError, KeyError):
                return self.reply(400, {"error": "expected {\"app_id\": ...}"})
            if self.path == "/api/stop":
                return self.api(lambda: shell.stop(app_id))
            confirm = body.get("confirm_stop") is True
            if body.get("own") is True:
                return self.api(lambda: shell.launch(app_id, confirm_stop=confirm, own=True))
            self.api(lambda: shell.launch(app_id, confirm_stop=confirm))

        def log_message(self, fmt, *args):
            print(f"shell: {self.command} {self.path.split('?')[0]}", file=sys.stderr, flush=True)

    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    env = dict(os.environ)
    web = Path(env.get("SHELL_WEB", Path(__file__).parent / "web"))
    port = int(env.get("SHELL_PORT", "8970"))
    srv = make_server(RunnerShell(env), web, "127.0.0.1", port)
    print(f"shell: serving {web} on 127.0.0.1:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
