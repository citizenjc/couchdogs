#!/usr/bin/env python3
"""Couchdogs household LAN page (M7c).

A phone or laptop on the home network pairs a Moonlight device, uses the store
and runs the first-run wizard here, without the TV. It is a thin layer over the
same two things the TV's shell uses: the runner's internal API and the server's
pair socket. RunnerShell and PairSocket come from the shell's code (mounted
read-only), not a copy.

  GET  /                          the page (static/; its client download
                                  link is CLIENT_RELEASES_URL, default our
                                  releases)
  GET  /api/me                    {signed_in, wizard}; no cookie needed
  POST /api/login {code}          200 and the session cookie | 401 | 429 locked
  POST /api/logout                clears the cookie
  Signed in only (401 otherwise, asked of the runner on every request, so a
  sign-out ends every session at once):
  POST /api/signout               ends every browser's session, this one too
  GET  /api/pair                  {"pending": [{id, name, address}]}
  POST /api/pair {id, pin, name?}
                                  {"ok": true} | 409 {"error"}; name is what the
                                  device is (ADR 0029), the TV's PIN card asks
                                  the same and the server cleans it
  GET  /api/devices               {"devices": [{id, name}]}, the paired devices
  POST /api/devices/rename {id, name}, POST /api/devices/forget {id}
                                  {"ok": true} | 409 {"error"} (ADR 0029): with no
                                  TV this page is where a lost device is forgotten
  GET  /api/store, POST /api/store/install|remove {app_id}   as the runner answers
  GET  /api/store/icon/<id>       that app's icon, from the runner's verified store
                                  cache (ADR 0030)
  GET  /api/household, POST /api/household/wizard             as the runner answers
  GET  /api/typing, POST /api/type {screen, text | key}       as the runner answers:
                                  type into the app in front on a screen (ADR 0038)
  GET  /api/bluetooth, POST /api/bluetooth {op: scan|pair|disconnect|forget, address?}
                                  as the runner answers: the household's Bluetooth
                                  (ADR 0038), so a phone pairs a remote that
                                  auto-pair skipped and disconnects a connected
                                  one. MAC addresses are request keys only, never text

Every POST needs Content-Type: application/json: with SameSite=Strict that
keeps another site's form from acting. Every request needs a Host that is an
IP address, localhost, WEB_URL's name or a name in WEB_HOSTS (421 otherwise):
without that check a website a household member opens could rebind its own
name to this machine and drive the page from their browser. Nothing secret is ever logged or put in
a URL; the token lives only in an HttpOnly cookie.
"""
import html
import ipaddress
import json
import os
import re
import threading
import sys
import time
import traceback
import urllib.parse
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# The shell's code is mounted at /couchdogs/shell (tests point it elsewhere).
sys.path.insert(0, os.environ.get("WEB_SHELL_PATH", "/couchdogs/shell"))
from server import PIN, RunnerShell, ShellError  # noqa: E402
import mimetypes  # noqa: E402

COOKIE = "couchdogs_session"
COOKIE_MAX_AGE = 30 * 24 * 3600  # as long as a session token lives
MAX_BODY = 16 * 1024
MAX_TOKEN = 256
LOCKOUT_TRIES = 5
LOCKOUT_SECONDS = 60
# A flood of addresses must not grow memory without bound.
LOCKOUT_MAX_ADDRESSES = 1024
CSP = "default-src 'self'"
# An app's icon, by id only (the runner looks the id up in the verified index).
ICON_PATH = re.compile(r"^/api/store/icon/([a-z0-9-]+)$")


def allowed_hosts(env) -> set[str]:
    """Host names the page answers to besides IP addresses and localhost."""
    names = set()
    web_url = env.get("WEB_URL") or ""
    if web_url:
        name = urllib.parse.urlsplit(web_url).hostname
        if name:
            names.add(name.lower())
    names.update(n.lower() for n in (env.get("WEB_HOSTS") or "").replace(",", " ").split())
    return names


# Where the Get the app card sends the client download. The placeholder in
# index.html is replaced with this, escaped, so the link always points at the
# page's own builds.
DEFAULT_CLIENT_URL = "https://github.com/citizenjc/couchdogs/releases/latest"
CLIENT_PLACEHOLDER = "__CLIENT_RELEASES_URL__"


def client_url(env) -> str:
    # Only a web link: escaping keeps the value inside the href, but a
    # javascript: (or any other scheme) value would still run or misfire
    # when a household member taps it.
    url = (env.get("CLIENT_RELEASES_URL") or "").strip()
    if url.lower().startswith(("https://", "http://")):
        return url
    return DEFAULT_CLIENT_URL


def host_ok(header: str | None, names: set[str]) -> bool:
    """The Host header names this machine: an IP literal, localhost or a known name."""
    if not header:
        return False
    if header.startswith("["):
        end = header.find("]")
        rest = header[end + 1:]
        if end < 0 or (rest and not (rest.startswith(":") and rest[1:].isdigit())):
            return False
        try:
            ipaddress.IPv6Address(header[1:end])
            return True
        except ValueError:
            return False
    name, _, port = header.partition(":")
    if port and not port.isdigit():
        return False
    try:
        ipaddress.IPv4Address(name)
        return True
    except ValueError:
        pass
    name = name.lower()
    return name == "localhost" or name in names


class Lockout:
    """Failed sign-ins per client address: five inside a minute lock that address.

    A try is reserved before the runner is asked and counted until it answers,
    so tries sent at once cannot slip past the check while the first ones are
    still being checked. A wrong sign-in code counts, so guessing six digits
    over the LAN gets five tries a minute per address (ADR 0031).
    """

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.failures: dict[str, list[float]] = {}
        self.in_flight: dict[str, int] = {}

    def _prune(self) -> None:
        cutoff = self.clock() - LOCKOUT_SECONDS
        for addr in [a for a, times in self.failures.items() if times[-1] <= cutoff]:
            del self.failures[addr]

    def locked(self, addr: str) -> bool:
        self._prune()
        return len(self.failures.get(addr, ())) + self.in_flight.get(addr, 0) >= LOCKOUT_TRIES

    def start(self, addr: str) -> bool:
        """Reserve a try; False when the address is locked."""
        if self.locked(addr):
            return False
        self.in_flight[addr] = self.in_flight.get(addr, 0) + 1
        return True

    def done(self, addr: str) -> None:
        left = self.in_flight.get(addr, 0) - 1
        if left > 0:
            self.in_flight[addr] = left
        else:
            self.in_flight.pop(addr, None)

    def fail(self, addr: str) -> None:
        self._prune()
        if addr not in self.failures and len(self.failures) >= LOCKOUT_MAX_ADDRESSES:
            # Full of live entries: forget the one that failed longest ago.
            del self.failures[min(self.failures, key=lambda a: self.failures[a][-1])]
        times = self.failures.setdefault(addr, [])
        times.append(self.clock())
        del times[:-LOCKOUT_TRIES]

    def clear(self, addr: str) -> None:
        self.failures.pop(addr, None)


def session_cookie(token: str | None) -> str:
    base = f"{COOKIE}={token or ''}; HttpOnly; SameSite=Strict; Path=/"
    return f"{base}; Max-Age={COOKIE_MAX_AGE}" if token else f"{base}; Max-Age=0"


class Server(ThreadingHTTPServer):
    # The stdlib listens with a backlog of 5: a burst of connects (a page and
    # its assets from a few phones, or a code guesser) got connection resets
    # instead of a queue, and the lockout test saw them under load.
    request_queue_size = 64


def make_server(shell: RunnerShell, static: Path, host: str, port: int,
                clock=time.monotonic, hosts: set[str] = frozenset(),
                client_url: str = DEFAULT_CLIENT_URL) -> ThreadingHTTPServer:
    root = Path(static).resolve()
    names = {n.lower() for n in hosts}
    lockout = Lockout(clock)
    lock_guard = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def send(self, code: int, data: bytes, ctype: str, cookie: str | None = None, page: bool = False):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if page:
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Content-Security-Policy", CSP)
            else:
                self.send_header("Cache-Control", "no-store")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            self.wfile.write(data)

        def reply(self, code: int, body: dict, cookie: str | None = None) -> None:
            self.send(code, json.dumps(body).encode(), "application/json", cookie)

        def api(self, call, error_code: int = 400, code: int = 200) -> None:
            try:
                self.reply(code, call())
            except ShellError as e:
                self.reply(e.code or error_code, e.body if e.body is not None else {"error": str(e)})
            except Exception as e:  # the page must still hear about it
                traceback.print_exc()
                self.reply(500, {"error": f"internal error ({e.__class__.__name__}), see the web log"})

        def token(self) -> str | None:
            jar = SimpleCookie()
            try:
                jar.load(self.headers.get("Cookie", ""))
            except CookieError:
                return None
            morsel = jar.get(COOKIE)
            if morsel is None or not morsel.value or len(morsel.value) > MAX_TOKEN:
                return None
            return morsel.value

        def signed_in(self) -> bool:
            token = self.token()
            if token is None:
                return False
            try:
                shell._runner("POST", "/household/session", {"token": token}, relay_all=True)
                return True
            except ShellError as e:
                if e.code == 401:
                    return False
                raise

        def body(self) -> dict | None:
            """The JSON object sent, or None after answering 400/413/415."""
            ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if ctype != "application/json":
                self.reply(415, {"error": "send application/json"})
                return None
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                length = -1
            if length < 0:
                self.reply(400, {"error": "bad Content-Length"})
                return None
            if length > MAX_BODY:
                self.reply(413, {"error": "request too large"})
                return None
            try:
                body = json.loads(self.rfile.read(length))
            except ValueError:
                body = None
            if not isinstance(body, dict):
                self.reply(400, {"error": "expected a JSON object"})
                return None
            return body

        def login(self, code: str):
            """Ask the runner to sign in; returns (status, body, cookie)."""
            try:
                answer = shell._runner("POST", "/household/login", {"code": code}, relay_all=True)
            except ShellError as e:
                return e.code or 502, (e.body if e.body is not None else {"error": str(e)}), None
            token = answer.get("token") if isinstance(answer, dict) else None
            if not isinstance(token, str) or not token:
                return 502, {"error": "the runner answered something unexpected"}, None
            return 200, {}, session_cookie(token)

        def foreign(self) -> bool:
            """Answer 421 (and say True) when the Host is not this machine."""
            if host_ok(self.headers.get("Host"), names):
                return False
            self.send(421, b"open this page by the machine's address", "text/plain", page=True)
            return True

        def do_GET(self):
            if self.foreign():
                return
            path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
            if path == "/api/me":
                def me():
                    house = shell.household()
                    return {"signed_in": self.signed_in(), "wizard": bool(house.get("wizard"))}
                return self.api(me, error_code=502)
            if path.startswith("/api/"):
                icon = ICON_PATH.match(path)
                if icon:
                    try:
                        if not self.signed_in():
                            return self.reply(401, {"error": "not signed in"})
                    except ShellError as e:
                        return self.reply(502, {"error": str(e)})
                    try:
                        data, ctype = shell.icon(icon.group(1))
                    except ShellError as e:
                        return self.send(e.code or 502, b"no icon", "text/plain")
                    return self.send(200, data, ctype)
                routes = {"/api/pair": lambda: {"pending": shell.pair.pending()},
                          "/api/devices": shell.devices,
                          "/api/store": shell.store, "/api/household": shell.household,
                          "/api/typing": lambda: shell._runner("GET", "/typing", relay_all=True),
                          "/api/bluetooth": shell.bluetooth}
                if path not in routes:
                    return self.reply(404, {"error": "not found"})
                try:
                    if not self.signed_in():
                        return self.reply(401, {"error": "not signed in"})
                except ShellError as e:
                    return self.reply(502, {"error": str(e)})
                return self.api(routes[path], error_code=503)
            try:
                file = (root / path.lstrip("/")).resolve()
                if file.is_dir():
                    file = file / "index.html"
                found = file.is_relative_to(root) and file.is_file()
            except (OSError, ValueError):  # e.g. a NUL in the path
                found = False
            if not found:
                return self.send(404, b"not found", "text/plain", page=True)
            ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            data = file.read_bytes()
            if file.name == "index.html" and CLIENT_PLACEHOLDER.encode() in data:
                # The client download link comes from the environment, escaped,
                # into the href attribute (M8b).
                filled = html.escape(client_url, quote=True).encode()
                data = data.replace(CLIENT_PLACEHOLDER.encode(), filled)
            return self.send(200, data, ctype, page=True)

        def do_POST(self):
            if self.foreign():
                return
            path = urllib.parse.urlsplit(self.path).path
            open_routes = ("/api/login", "/api/logout")
            signed_routes = ("/api/pair", "/api/store/install", "/api/store/remove", "/api/signout",
                             "/api/household/wizard",
                             "/api/devices/rename", "/api/devices/forget", "/api/type",
                             "/api/bluetooth")
            if path not in open_routes + signed_routes:
                return self.reply(404, {"error": "not found"})
            body = self.body()
            if body is None:
                return
            if path == "/api/logout":
                return self.reply(200, {}, session_cookie(None))
            if path == "/api/login":
                return self.do_login(body)
            try:
                if not self.signed_in():
                    return self.reply(401, {"error": "not signed in"})
            except ShellError as e:
                return self.reply(502, {"error": str(e)})
            if path == "/api/signout":
                # Every session ends, this browser's too: the cookie goes with it
                # and the page shows the sign-in form again.
                try:
                    shell.signout(page=True)
                except ShellError as e:
                    return self.reply(e.code or 400, e.body if e.body is not None else {"error": str(e)})
                return self.reply(200, {}, session_cookie(None))
            if path == "/api/household/wizard":
                apps = body.get("apps")
                if not isinstance(apps, list) or not all(isinstance(a, str) for a in apps):
                    return self.reply(400, {"error": 'expected {"apps": [ids]}'})
                return self.api(lambda: shell.wizard(apps))
            if path == "/api/pair":
                id, pin = body.get("id"), body.get("pin")
                # The pick from the form (ADR 0029); the server cleans it and a
                # page that sends none keeps the device's DNS name.
                name = body.get("name")
                if name is not None and not isinstance(name, str):
                    name = None
                # Checked before the socket is opened, as the TV's shell does.
                if not isinstance(id, str) or not id or not isinstance(pin, str) or not PIN.fullmatch(pin):
                    return self.reply(400, {"error": 'expected {"id": "<id>", "pin": "1234"}'})
                return self.api(lambda: shell.pair.pin(id, pin, name), error_code=409)
            if path == "/api/type":
                # Only the shape here; the runner checks the text and the key.
                fields = {k: body[k] for k in ("screen", "text", "key") if k in body}
                if not isinstance(fields.get("screen"), str):
                    return self.reply(400, {"error": 'expected {"screen": ..., "text" or "key": ...}'})
                return self.api(lambda: shell._runner("POST", "/type", fields, relay_all=True))
            if path == "/api/bluetooth":
                op, address = body.get("op"), body.get("address")
                if op not in ("scan", "pair", "disconnect", "forget"):
                    return self.reply(400, {"error": 'expected {"op": "scan" | "pair" | "disconnect" | "forget"}'})
                fields = {"op": op}
                if isinstance(address, str) and address:
                    fields["address"] = address
                return self.api(lambda: shell.bluetooth_op(fields))
            if path in ("/api/devices/rename", "/api/devices/forget"):
                # Checked as the shell checks them; the server cleans the name.
                id, name = body.get("id"), body.get("name")
                if not isinstance(id, str) or not id:
                    return self.reply(400, {"error": 'expected {"id": "<device id>"}'})
                if path == "/api/devices/forget":
                    return self.api(lambda: shell.forget_device(id), error_code=409)
                if not isinstance(name, str) or not name.strip():
                    return self.reply(400, {"error": 'expected {"id": "<device id>", "name": "Phone"}'})
                return self.api(lambda: shell.rename_device(id, name), error_code=409)
            app_id = body.get("app_id")
            if not isinstance(app_id, (str, int)) or isinstance(app_id, bool) or app_id == "":
                return self.reply(400, {"error": 'expected {"app_id": ...}'})
            app_id = str(app_id)
            if path == "/api/store/install":
                return self.api(lambda: shell.install(app_id), code=202)
            return self.api(lambda: shell.remove_app(app_id))

        def do_login(self, body: dict) -> None:
            addr = self.client_address[0]
            code = body.get("code")
            if not isinstance(code, str):
                return self.reply(400, {"error": 'expected {"code": "123456"}'})
            with lock_guard:
                if not lockout.start(addr):
                    return self.reply(429, {"error": "too many tries, wait a minute"})
            try:
                code_status, answer, cookie = self.login(code)
            except BaseException:
                with lock_guard:
                    lockout.done(addr)
                raise
            with lock_guard:
                lockout.done(addr)
                if code_status == 401:
                    lockout.fail(addr)
                elif code_status == 200:
                    lockout.clear(addr)
            self.reply(code_status, answer, cookie)

        def log_message(self, fmt, *args):
            # Method and path only: no query, header, body or address detail.
            print(f"web: {self.command} {self.path.split('?')[0]}", file=sys.stderr, flush=True)

    return Server((host, port), Handler)


def main() -> None:
    env = dict(os.environ)
    static = Path(env.get("WEB_STATIC", Path(__file__).parent / "static"))
    port = int(env.get("WEB_LISTEN_PORT", "8970"))
    srv = make_server(RunnerShell(env), static, "0.0.0.0", port, hosts=allowed_hosts(env),
                      client_url=client_url(env))
    print(f"web: serving {static} on 0.0.0.0:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
