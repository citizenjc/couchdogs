#!/usr/bin/env python3
"""Couchdogs shell backend (ADR 0010, 0013).

Serves the home screen page to the kiosk on 127.0.0.1 and passes the page's
calls to the runner's internal API at RUNNER_URL:

  GET  /api/home                            {"apps": [{id, title, icon, running, front, shown}],
                                            "errors"?: [...],
                                            "pairing"?: [{id, name, address}],
                                            "join"?: [{screen, title, front_title,
                                                       away_minutes}],
                                            "joined"?: screen|null,
                                            "left"?: {screen, app_id, title,
                                                       screen_name}|null,
                                            "watchers"?: [{screen, title}]}
  POST /api/launch {app_id, confirm_stop?}  {"started"} | {"front"} | {"needs_stop": [ids]}
                                            (ask, then send again with confirm_stop: true)
  POST /api/stop   {app_id}                 the runner's answer
  POST /api/home                            shell in front, apps keep running (the
                                            start card's Back); the runner's state
  POST /api/pair   {id, pin, name?}         {"ok": true} | 409 {"error": text};
                                            name is the PIN card's pick
                                            (Handheld, Phone, ...), ADR 0029
  POST /api/join   {screen}                 the runner's home state, now joined
  POST /api/left   {app_id?}                answered the card about the app this
                                            home left in front on the screen it
                                            joined (the TV's own home has the
                                            same card; ADR 0033 amendment): no
                                            app_id dismisses it, one closes that
                                            app there; the runner's home state
  POST /api/unshare {screen}                this screen stops the watcher in
                                            `screen` ("tv" or a device) watching
                                            it: the runner's home state, now
                                            without it (M6c)
  POST /api/notify {text}                   one status pill notice on this screen
                                            (ADR 0033), through the runner's
                                            /notify: the page's own toasts, so
                                            they look the same as every other one
  POST /api/settings {joinable}             "Others can join this screen" on this
                                            home's screen; the runner's home state
                                            (ADR 0027)
  POST /api/settings {group_by_kind}        the household's grouping and clock,
  POST /api/settings {clock}                from any home (a device's change is
                                            toasted on the TV, ADR 0029); the
                                            runner's home state
  POST /api/settings {picture_size}         the TV's picture size ("3840x2160"),
                                            alone; the runner restarts the TV's
                                            screen (ADR 0034)

  GET  /api/devices                         the paired devices, {id, name}
  POST /api/devices/rename {id, name}       {"ok": true}; 409 with the server's text
  POST /api/devices/forget {id}              {"ok": true}; the device must pair again
                                            (ADR 0029, through the pair socket)
  POST /api/launch                          an app that runs on another screen
                                            answers 409 {"error", "busy": {screen,
                                            title, join, own}} as the runner sent it
  POST /api/launch {.., own: true}          a second copy (recipes with copies: many
                                            only; none today, ADR 0027)

  GET  /api/store                           the catalogue, with each app's state,
                                            install progress and last error, the
                                            plain `uses` lines and `store_error`
  GET  /api/store/icon/<id>                 that app's icon, from the runner's
                                            verified cache (ADR 0030)
  POST /api/store/install {app_id}          202 {"queued"}; any refusal or failure
                                            keeps the runner's status and body
                                            (507 no disk space, 400 cannot install,
                                            503 docker down)
  POST /api/store/remove  {app_id}          {"removed"}; 409 while it runs or
                                            installs, other codes as sent

  GET  /api/household                       first-run state (M7c): {wizard, watch,
                                            play, web_port, web_url?}
  POST /api/household/code {}               {code, expires_in, address, last_login}:
                                            the code a home shows, the window it
                                            works in, and when a browser last
                                            signed in with one (ADR 0031)
  POST /api/household/signout {}            {}; every browser must sign in again
  POST /api/household/wizard {apps}         {"queued": [ids]}; 409 once done
                                            All four go to the runner as sent, status
                                            and body back unchanged. There is no login
                                            here: every home's shell is the TV in the
                                            room or a paired device. The page treats
                                            any non-200 from GET as "no wizard".

A remote device's shell (M6c, ADR 0025) gets `join` and `joined` in its home:
the screens it can join (the TV and the other devices) and the one it has
joined. Joining shows the device that screen and makes its pad a player there;
Home on the pad brings it back. A screen opened as a test is never listed.
Every home also gets `watchers`: the screens watching it (the TV while it shows
it, and the devices joined to it), which A turns into "Stop sharing" (M6c).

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
# An app's icon, by id: the id is looked up in the index by the runner, so no
# part of this path becomes a file name here.
ICON_PATH = re.compile(r"^/api/store/icon/([a-z0-9-]+)$")
MAX_ICON = 2 * 1024 * 1024
# The two clock forms the household may pick (ADR 0029).
CLOCKS = ("24h", "12h")
SETTINGS_HINT = ('expected {"joinable": true|false}, {"group_by_kind": true|false}, '
                 '{"clock": "24h"|"12h"} or {"picture_size": "1920x1080"}')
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
            body["own"] = True  # a second copy, `copies: many` only (ADR 0027)
        return self._runner("POST", "/launch", body, timeout=RUNNER_ACTION_TIMEOUT)

    def notify(self, text: str, seconds: float = 4.0) -> dict:
        """POST /api/notify: one toast on this screen's pill (ADR 0033).

        The runner's path is the same on every home: a device shell's RUNNER_URL
        already ends in /screens/<device>, so this reaches that screen's route,
        and the TV's reaches the bare /notify. A notice never fails the caller:
        the runner answers shown true or false.
        """
        return self._runner("POST", "/notify", {"op": "toast", "text": text,
                                                "seconds": seconds})

    def settings(self, body: dict) -> dict:
        """POST /api/settings: one screen's own value, or the household's.

        The runner decides what is a household value and tells the TV when a
        device changed one (ADR 0029), so the body goes as the page sent it.
        """
        return self._runner("POST", "/settings", body)

    # The paired devices (ADR 0029), through the pair socket: the shell never
    # reaches the server's own port.
    def devices(self) -> dict:
        return {"devices": self.pair.devices()}

    # Bluetooth (ADR 0038): the household's, through the runner, 1:1.
    def bluetooth(self) -> dict:
        return self._runner("GET", "/bluetooth", relay_all=True)

    def bluetooth_op(self, body: dict) -> dict:
        return self._runner("POST", "/bluetooth", body, relay_all=True)

    def rename_device(self, id: str, name: str) -> dict:
        return self.pair.rename(id, name)

    def forget_device(self, id: str) -> dict:
        return self.pair.forget(id)

    def stop(self, app_id: str) -> dict:
        return self._runner("POST", "/stop", {"app_id": app_id}, timeout=RUNNER_ACTION_TIMEOUT)

    def go_home(self) -> dict:
        return self._runner("POST", "/home", {})

    def join(self, screen: str) -> dict:
        """Join `screen` ("tv" or another device's): the runner's home, joined."""
        return self._runner("POST", "/join", {"screen": screen})

    def left(self, app_id: str | None = None) -> dict:
        """Answer the card about the app this home left in front (ADR 0033
        amendment): no app id dismisses it, one closes that app there.

        The path is the same on every home, as unshare's is: a device shell's
        RUNNER_URL ends in /screens/<device>, so this reaches that screen's own
        route, and the TV's reaches the bare /left. The runner refuses an app
        that is not the one it noted for this home.
        """
        return self._runner("POST", "/left", {"app_id": app_id} if app_id else {},
                            timeout=RUNNER_ACTION_TIMEOUT)

    def unshare(self, screen: str) -> dict:
        """Stop `screen` ("tv" or a device) watching this one; the runner's home.

        The path is the same on every home: a device shell's RUNNER_URL already
        ends in /screens/<device>, so this reaches that screen's own route, and
        the TV's reaches the bare /unshare (M6c).
        """
        return self._runner("POST", "/unshare", {"screen": screen})

    def store(self) -> dict:
        return self._runner("GET", "/store", relay_all=True)

    def icon(self, app_id: str) -> tuple[bytes, str]:
        """An app's icon from the runner's verified store cache (ADR 0030)."""
        req = urllib.request.Request(self.url + "/store/icon/" + urllib.parse.quote(app_id))
        try:
            with urllib.request.urlopen(req, timeout=RUNNER_TIMEOUT) as resp:
                return (resp.read(MAX_ICON),
                        resp.headers.get("Content-Type") or "application/octet-stream")
        except urllib.error.HTTPError as e:
            e.close()
            raise ShellError("no icon", e.code if e.code == 404 else None) from None
        except OSError as e:
            raise ShellError(f"runner is not reachable ({e.__class__.__name__})") from None

    def install(self, app_id: str) -> dict:
        # A build refused for no disk (507) or a recipe that cannot build (400)
        # carries text written for the couch: status and body go as sent.
        return self._runner("POST", "/store/install", {"app_id": app_id}, relay_all=True)

    def remove_app(self, app_id: str) -> dict:
        # 409 while the app runs on a screen or is installing; any other status
        # the runner answers (404, 503) reaches the page the same way.
        return self._runner("POST", "/store/remove", {"app_id": app_id}, relay_all=True)

    # The household (M7c): proxied 1:1. A code only ever travels in a body.
    def household(self) -> dict:
        return self._runner("GET", "/household", relay_all=True)

    def code(self, seen=None) -> dict:
        """Show the sign-in code: the runner opens the window it works in.

        `seen` is the last sign-in the card knew of, sent so a poll that lands
        after a browser signed in does not reopen the used code's window (ADR
        0031).
        """
        body = {"last_login": seen} if isinstance(seen, (int, float)) and not isinstance(seen, bool) else {}
        return self._runner("POST", "/household/code", body, relay_all=True)

    def signout(self, page: bool = False) -> dict:
        """Sign out every browser. `page`: asked from the LAN page, not a home,
        so the runner's toast on the homes does not name the TV."""
        return self._runner("POST", "/household/signout", {"page": True} if page else {},
                            relay_all=True)

    def wizard(self, apps) -> dict:
        return self._runner("POST", "/household/wizard", {"apps": apps},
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

    def pin(self, id: str, pin: str, name: str | None = None) -> dict:
        request = {"op": "pin", "id": id, "pin": pin}
        if name:
            # The card's pick (ADR 0029): the server cleans it, and a device whose
            # pick was dropped keeps its DNS name.
            request["name"] = name
        answer = self._ask(request)
        if answer.get("error"):
            raise ShellError(str(answer["error"]))
        return {"ok": True}

    def devices(self) -> list[dict]:
        """The paired devices: id and name, as Settings > Devices lists them."""
        answer = self._ask({"op": "devices"})
        if answer.get("error"):
            raise ShellError(str(answer["error"]))
        devices = answer.get("devices")
        if not isinstance(devices, list):
            raise ShellError("the server answered something unexpected")
        return [{"id": str(d.get("id", "")), "name": str(d.get("name", ""))}
                for d in devices if isinstance(d, dict)]

    def rename(self, id: str, name: str) -> dict:
        answer = self._ask({"op": "rename", "id": id, "name": name})
        if answer.get("error"):
            raise ShellError(str(answer["error"]))
        return {"ok": True}

    def forget(self, id: str) -> dict:
        answer = self._ask({"op": "forget", "id": id})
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
            # An icon's type comes from its file name: mean it.
            self.send_header("X-Content-Type-Options", "nosniff")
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
            icon = ICON_PATH.match(path)
            if icon:
                return self.send_icon(icon.group(1))
            if path == "/api/household":
                return self.api(shell.household)
            if path == "/api/devices":
                return self.api(shell.devices)
            if path == "/api/bluetooth":
                return self.api(shell.bluetooth)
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

        def send_icon(self, app_id: str) -> None:
            try:
                data, ctype = shell.icon(app_id)
            except ShellError as e:
                return self.send(e.code or 502, b"no icon", "text/plain")
            self.send(200, data, ctype)

        def do_POST(self):
            if self.path == "/api/home":  # no body needed
                return self.api(shell.go_home)
            if self.path not in ("/api/launch", "/api/stop", "/api/pair", "/api/join",
                             "/api/unshare", "/api/left", "/api/notify",
                             "/api/settings", "/api/devices/rename", "/api/devices/forget",
                             "/api/store/install", "/api/store/remove",
                             "/api/household/code", "/api/household/signout",
                             "/api/household/wizard", "/api/bluetooth"):
                return self.reply(404, {"error": "not found"})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            except ValueError:
                body = None
            if self.path == "/api/notify":
                text = body.get("text") if isinstance(body, dict) else None
                seconds = body.get("seconds", 4) if isinstance(body, dict) else 4
                if (not isinstance(text, str) or not text.strip()
                        or not isinstance(seconds, (int, float)) or isinstance(seconds, bool)
                        or not 0 < seconds <= 60):
                    return self.reply(400, {"error": 'expected {"text": "...", "seconds": 4}'})
                return self.api(lambda: shell.notify(text.strip()[:200], float(seconds)))
            if self.path == "/api/bluetooth":
                op = body.get("op") if isinstance(body, dict) else None
                address = body.get("address") if isinstance(body, dict) else None
                if op not in ("scan", "pair", "forget") or (
                        op != "scan" and not isinstance(address, str)):
                    return self.reply(400, {"error": 'expected {"op": "scan" | "pair" | "forget", "address"}'})
                wanted = {"op": op} if op == "scan" else {"op": op, "address": address}
                return self.api(lambda: shell.bluetooth_op(wanted))
            if self.path == "/api/household/code":
                seen = body.get("last_login") if isinstance(body, dict) else None
                return self.api(lambda: shell.code(seen))
            if self.path == "/api/household/signout":
                return self.api(shell.signout)
            if self.path == "/api/household/wizard":
                apps = body.get("apps") if isinstance(body, dict) else None
                if not isinstance(apps, list) or not all(isinstance(a, str) for a in apps):
                    return self.reply(400, {"error": 'expected {"apps": [ids]}'})
                return self.api(lambda: shell.wizard(apps))
            if self.path == "/api/pair":
                id = body.get("id") if isinstance(body, dict) else None
                pin = body.get("pin") if isinstance(body, dict) else None
                # The card's pick (ADR 0029), optional: the server owns the
                # cleaning, so only the type is checked here.
                name = body.get("name") if isinstance(body, dict) else None
                if name is not None and not isinstance(name, str):
                    name = None
                # Checked before the socket is opened: a PIN the server would
                # refuse never leaves this container.
                if not isinstance(id, str) or not id or not isinstance(pin, str) or not PIN.fullmatch(pin):
                    return self.reply(400, {"error": 'expected {"id": "<id>", "pin": "1234"}'})
                # 409: the socket answered with an error the card shows as is.
                return self.api(lambda: shell.pair.pin(id, pin, name), error_code=409)
            if self.path in ("/api/devices/rename", "/api/devices/forget"):
                id = body.get("id") if isinstance(body, dict) else None
                name = body.get("name") if isinstance(body, dict) else None
                if not isinstance(id, str) or not id:
                    return self.reply(400, {"error": 'expected {"id": "<device id>"}'})
                if self.path == "/api/devices/forget":
                    return self.api(lambda: shell.forget_device(id), error_code=409)
                if not isinstance(name, str) or not name.strip():
                    return self.reply(400, {"error": 'expected {"id": "<device id>", "name": "Phone"}'})
                return self.api(lambda: shell.rename_device(id, name), error_code=409)
            if self.path == "/api/join":
                screen = body.get("screen") if isinstance(body, dict) else None
                if not isinstance(screen, str) or not screen:
                    return self.reply(400, {"error": 'expected {"screen": "tv"}'})
                return self.api(lambda: shell.join(screen))
            if self.path == "/api/left":
                # No app id: the card was dismissed. One: close it there.
                app_id = body.get("app_id") if isinstance(body, dict) else None
                if app_id is not None and (not isinstance(app_id, str) or not app_id):
                    return self.reply(400, {"error": 'expected {"app_id": "..."}'})
                return self.api(lambda: shell.left(app_id))
            if self.path == "/api/unshare":
                # M6c: this screen stops a watcher. Either screen answers 400
                # for a malformed "tv" or device id, as /api/join does.
                screen = body.get("screen") if isinstance(body, dict) else None
                if not isinstance(screen, str) or not screen:
                    return self.reply(400, {"error": 'expected {"screen": "tv"}'})
                return self.api(lambda: shell.unshare(screen))
            if self.path == "/api/settings":
                # ADR 0027's per-screen value and ADR 0029's household ones, as the
                # page sent them; the runner decides who may set which.
                wanted = ({key: body[key] for key in ("joinable", "group_by_kind", "clock",
                                                      "picture_size")
                           if key in body} if isinstance(body, dict) else {})
                if not wanted:
                    return self.reply(400, {"error": SETTINGS_HINT})
                if not all(isinstance(wanted[key], bool) for key in ("joinable", "group_by_kind")
                           if key in wanted) or wanted.get("clock", "24h") not in CLOCKS:
                    return self.reply(400, {"error": SETTINGS_HINT})
                # Which sizes this TV shows is the runner's to say (ADR 0034).
                if not isinstance(wanted.get("picture_size", ""), str):
                    return self.reply(400, {"error": SETTINGS_HINT})
                return self.api(lambda: shell.settings(wanted))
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
