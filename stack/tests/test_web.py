"""The household LAN page (M7c, ADR 0031): the sign-in code, the routes behind
it, the lockout, and signing every browser out."""
import http.client
import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import STACK

sys.path.insert(0, str(STACK / "shell"))
sys.path.insert(0, str(STACK / "web"))
import server  # noqa: E402
import web  # noqa: E402

CODE = "123456"
WRONG_CODE = "000000"
TOKEN = "1900000000.abcdef0123456789.deadbeef"
JSON = {"Content-Type": "application/json"}
COOKIE = {"Cookie": f"couchdogs_session={TOKEN}"}


@pytest.fixture
def runner():
    """A fake runner: records every call, signs in with CODE, knows TOKEN."""
    state = {"calls": [], "shown": True, "replies": {}}

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def answer(self, method, body):
            state["calls"].append((method, self.path, body))
            if (method, self.path) in state["replies"]:
                return self.reply(*state["replies"][(method, self.path)])
            if self.path == "/household" and method == "GET":
                return self.reply(200, {"wizard": True, "watch": [], "play": [], "web_port": 8970})
            if self.path == "/household/login":
                time.sleep(state.get("login_delay", 0))
                if body.get("code") == CODE and state["shown"]:
                    return self.reply(200, {"token": TOKEN})
                return self.reply(401, {"error": "wrong sign-in code"})
            if self.path == "/household/session":
                if body.get("token") == TOKEN:
                    return self.reply(200, {})
                return self.reply(401, {"error": "not signed in"})
            if self.path == "/household/signout":
                return self.reply(200, {})
            if self.path == "/household/wizard":
                return self.reply(200, {"queued": body.get("apps")})
            if self.path == "/store":
                return self.reply(200, {"apps": [{"id": "plex", "state": "available"}]})
            if self.path in ("/store/install", "/store/remove"):
                return self.reply(200, {"queued": body.get("app_id")})
            if self.path == "/typing":
                return self.reply(200, {"screens": [{"screen": "tv", "title": "The TV"}]})
            if self.path == "/type":
                return self.reply(200, {"sent": 1})
            if self.path == "/bluetooth":
                return self.reply(200, {"available": True, "problem": None, "scanning": False,
                                        "devices": [{"address": "AA:BB:CC:DD:EE:01", "name": "Pad",
                                                     "kind": "pad", "paired": False,
                                                     "connected": False, "state": None}]})
            self.reply(404, {"error": "unknown"})

        def do_GET(self):
            if self.path.startswith("/store/icon/"):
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
            self.answer("GET", None)

        def do_POST(self):
            self.answer("POST", json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    state["url"] = f"http://127.0.0.1:{srv.server_address[1]}"
    yield state
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def pair_socket(tmp_path):
    path = tmp_path / "pair.sock"
    state = {"requests": [], "stop": threading.Event(),
             "reply": lambda r: {"pending": [{"id": "d1", "name": "Phone", "address": "10.0.0.5"}]}
             if r["op"] == "list" else {}}
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    sock.listen()
    sock.settimeout(0.1)

    def serve():
        while not state["stop"].is_set():
            try:
                conn, _ = sock.accept()
            except OSError:
                continue
            with conn:
                try:
                    state["requests"].append(json.loads(conn.makefile("rb").readline()))
                    conn.sendall(json.dumps(state["reply"](state["requests"][-1])).encode() + b"\n")
                except (OSError, ValueError):
                    pass

    threading.Thread(target=serve, daemon=True).start()
    yield state, str(path)
    state["stop"].set()
    sock.close()


class Web:
    def __init__(self, port, clock):
        self.port = port
        self.clock = clock

    def call(self, method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        conn.request(method, path, body=data, headers=headers if headers is not None else JSON)
        resp = conn.getresponse()
        payload = resp.read()
        conn.close()
        return resp, payload

    def json(self, method, path, body=None, headers=None):
        resp, payload = self.call(method, path, body, headers)
        return resp.status, json.loads(payload), resp


@pytest.fixture
def lan(runner, pair_socket, tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<h1>page</h1>")
    (static / "web.js").write_text("// js")
    (tmp_path / "web.py").write_text("secret source")
    clock = {"now": 1000.0}
    _, path = pair_socket
    shell = server.RunnerShell({"RUNNER_URL": runner["url"], "PAIR_SOCKET": path})
    srv = web.make_server(shell, static, "127.0.0.1", 0, clock=lambda: clock["now"])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield Web(srv.server_address[1], clock)
    srv.shutdown()
    srv.server_close()


def login_calls(runner):
    return [c for c in runner["calls"] if c[1] == "/household/login"]


# --- sign in ------------------------------------------------------------------

def test_login_sets_cookie_with_all_attributes(lan):
    status, body, resp = lan.json("POST", "/api/login", {"code": CODE})
    assert status == 200
    cookie = resp.getheader("Set-Cookie")
    assert cookie.startswith(f"couchdogs_session={TOKEN}")
    for attr in ("HttpOnly", "SameSite=Strict", "Path=/", "Max-Age=2592000"):
        assert attr in cookie
    assert TOKEN not in json.dumps(body)


def test_a_wrong_code_is_401_without_cookie(lan):
    status, body, resp = lan.json("POST", "/api/login", {"code": WRONG_CODE})
    assert status == 401 and body["error"] and resp.getheader("Set-Cookie") is None


def test_a_code_typed_with_its_space_is_the_same_code(lan, runner):
    # "123 456" is how it is read off a screen; the field allows the space and
    # the runner ignores spaces and dashes.
    runner["replies"][("POST", "/household/login")] = (200, {"token": TOKEN})
    assert lan.json("POST", "/api/login", {"code": "123 456"})[0] == 200
    assert ("POST", "/household/login", {"code": "123 456"}) in runner["calls"]


def test_a_code_while_no_screen_shows_one_is_401(lan, runner):
    # ADR 0031: the runner refuses it like a wrong code, so the page says the
    # same and the lockout counts it.
    runner["shown"] = False
    assert lan.json("POST", "/api/login", {"code": CODE})[0] == 401


def test_sixth_try_is_429_and_runner_saw_five(lan, runner):
    for _ in range(5):
        assert lan.json("POST", "/api/login", {"code": WRONG_CODE})[0] == 401
    status, body, _ = lan.json("POST", "/api/login", {"code": CODE})
    assert status == 429 and body == {"error": "too many tries, wait a minute"}
    assert len(login_calls(runner)) == 5


def test_parallel_tries_from_one_address_reach_the_runner_five_times(lan, runner):
    # Final review C1: the lockout was check-then-act around the runner call,
    # so tries sent at once all passed the check before the first failure was
    # counted (each one an scrypt, 16 MiB, in the runner).
    runner["login_delay"] = 0.2
    codes = []
    threads = [threading.Thread(target=lambda: codes.append(
        lan.json("POST", "/api/login", {"code": WRONG_CODE})[0])) for _ in range(30)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(login_calls(runner)) == 5
    assert sorted(codes) == [401] * 5 + [429] * 25


def test_lock_ends_after_a_minute(lan, runner):
    for _ in range(5):
        lan.json("POST", "/api/login", {"code": WRONG_CODE})
    lan.clock["now"] += 61
    assert lan.json("POST", "/api/login", {"code": CODE})[0] == 200


def test_success_clears_the_failures(lan):
    for _ in range(4):
        lan.json("POST", "/api/login", {"code": WRONG_CODE})
    assert lan.json("POST", "/api/login", {"code": CODE})[0] == 200
    for _ in range(4):
        assert lan.json("POST", "/api/login", {"code": WRONG_CODE})[0] == 401


def test_lockout_table_is_bounded(lan):
    # A flood of addresses cannot grow the table (the handler keys on the
    # client address; here the table is driven directly).
    table = web.Lockout(clock=lambda: lan.clock["now"])
    for i in range(5000):
        table.fail(f"10.{i // 256}.{i % 256}.1")
    assert len(table.failures) <= web.LOCKOUT_MAX_ADDRESSES
    lan.clock["now"] += 61
    table.fail("1.1.1.1")
    assert len(table.failures) == 1


def test_logout_clears_cookie(lan):
    status, _, resp = lan.json("POST", "/api/logout", {}, {**JSON, **COOKIE})
    assert status == 200 and "Max-Age=0" in resp.getheader("Set-Cookie")


def test_signout_every_browser_clears_this_one_too(lan, runner):
    # ADR 0031: the runner makes a new secret, so every session ends; this
    # browser goes back to the sign-in form like the others.
    status, _, resp = lan.json("POST", "/api/signout", {}, {**JSON, **COOKIE})
    assert status == 200 and "Max-Age=0" in resp.getheader("Set-Cookie")
    # It says it is the page, so the homes' toast does not name the TV.
    assert ("POST", "/household/signout", {"page": True}) in runner["calls"]


def test_a_failed_signout_keeps_this_browsers_cookie(lan, runner):
    runner["replies"][("POST", "/household/signout")] = (503, {"error": "runner is not reachable"})
    status, body, resp = lan.json("POST", "/api/signout", {}, {**JSON, **COOKIE})
    assert status == 503 and body == {"error": "runner is not reachable"}
    assert resp.getheader("Set-Cookie") is None


# --- me ------------------------------------------------------------------------

def test_me_without_cookie(lan):
    assert lan.json("GET", "/api/me")[:2] == (200, {"signed_in": False, "wizard": True})


def test_me_signed_in(lan, runner):
    assert lan.json("GET", "/api/me", headers=COOKIE)[1]["signed_in"] is True
    assert ("POST", "/household/session", {"token": TOKEN}) in runner["calls"]


@pytest.mark.parametrize("cookie", ["", "couchdogs_session", "a=b; ;;=\x00", 'couchdogs_session="unterminated',
                                    "couchdogs_session=" + "x" * 5000])
def test_malformed_cookie_is_not_signed_in(lan, cookie):
    status, body, _ = lan.json("GET", "/api/me", headers={"Cookie": cookie})
    assert status == 200 and body["signed_in"] is False
    assert lan.json("GET", "/api/store", headers={"Cookie": cookie})[0] == 401


# --- signed-in routes -----------------------------------------------------------

GETS = ["/api/pair", "/api/store", "/api/household", "/api/typing", "/api/bluetooth"]
POSTS = [("/api/pair", {"id": "d1", "pin": "1234"}), ("/api/store/install", {"app_id": "plex"}),
         ("/api/store/remove", {"app_id": "plex"}), ("/api/signout", {}),
         ("/api/household/wizard", {"apps": []}), ("/api/type", {"screen": "tv", "text": "hi"}),
         ("/api/bluetooth", {"op": "scan"})]


@pytest.mark.parametrize("path", GETS)
def test_get_routes_need_a_valid_cookie(lan, path):
    assert lan.json("GET", path)[0] == 401
    tampered = {"Cookie": "couchdogs_session=1900000000.abcdef0123456789.00000000"}
    assert lan.json("GET", path, headers=tampered)[0] == 401


@pytest.mark.parametrize("path,body", POSTS)
def test_post_routes_need_a_valid_cookie(lan, runner, path, body):
    assert lan.json("POST", path, body)[0] == 401
    tampered = {**JSON, "Cookie": "couchdogs_session=bad"}
    assert lan.json("POST", path, body, tampered)[0] == 401
    assert not [c for c in runner["calls"] if c[1] in ("/store/install", "/store/remove", "/household/wizard",
                                                      "/household/signout", "/type")]
    assert lan.json("POST", path, body, {**JSON, **COOKIE})[0] in (200, 202)


def test_pair_lists_and_sends_pin(lan, pair_socket):
    state, _ = pair_socket
    status, body, _ = lan.json("GET", "/api/pair", headers=COOKIE)
    assert status == 200 and body["pending"][0]["id"] == "d1"
    assert lan.json("POST", "/api/pair", {"id": "d1", "pin": "1234"}, {**JSON, **COOKIE})[:2] == (200, {"ok": True})
    assert {"op": "pin", "id": "d1", "pin": "1234"} in state["requests"]


def test_the_page_can_name_the_device_it_pairs(lan, pair_socket):
    # ADR 0029: the LAN page has a pairing form, so it asks what the device is
    # too; the server cleans and numbers the name.
    state, _ = pair_socket
    assert lan.json("POST", "/api/pair", {"id": "d1", "pin": "1234", "name": "Phone"},
                    {**JSON, **COOKIE})[:2] == (200, {"ok": True})
    assert {"op": "pin", "id": "d1", "pin": "1234", "name": "Phone"} in state["requests"]
    # A name that is not text is dropped, never sent.
    assert lan.json("POST", "/api/pair", {"id": "d1", "pin": "1234", "name": 7},
                    {**JSON, **COOKIE})[:2] == (200, {"ok": True})
    assert state["requests"][-1] == {"op": "pin", "id": "d1", "pin": "1234"}


def test_the_page_offers_the_five_kinds_for_a_pairing():
    # The page's own script (the test fixture serves a stub one) has the same
    # five kinds as the TV's card, and sends the pick with the PIN.
    script = (STACK / "web" / "static" / "web.js").read_text()
    assert 'DEVICE_KINDS = ["Handheld", "Phone", "Tablet", "Laptop", "PC"]' in script
    assert "name: pick.value" in script


def test_pair_refuses_a_bad_pin_before_the_socket(lan, pair_socket):
    state, _ = pair_socket
    for pin in ("12", "abcd", 1234, None):
        assert lan.json("POST", "/api/pair", {"id": "d1", "pin": pin}, {**JSON, **COOKIE})[0] == 400
    assert state["requests"] == []


def test_pair_error_from_the_socket_is_409(lan, pair_socket):
    pair_socket[0]["reply"] = lambda r: {"error": "wrong PIN"}
    status, body, _ = lan.json("POST", "/api/pair", {"id": "d1", "pin": "1234"}, {**JSON, **COOKIE})
    assert status == 409 and body["error"] == "wrong PIN"


def test_the_page_lists_renames_and_forgets_devices(lan, pair_socket):
    # A household may have no TV: this page must do what the TV's Settings,
    # Devices do (ADR 0029), signed in only.
    state, _ = pair_socket
    state["reply"] = lambda r: {"devices": [{"id": "c1", "name": "Handheld"}]} if r["op"] == "devices" else {}
    assert lan.json("GET", "/api/devices")[0] == 401
    status, body, _ = lan.json("GET", "/api/devices", headers=COOKIE)
    assert status == 200 and body == {"devices": [{"id": "c1", "name": "Handheld"}]}
    assert lan.json("POST", "/api/devices/rename", {"id": "c1", "name": "Phone"}, JSON)[0] == 401
    assert lan.json("POST", "/api/devices/rename", {"id": "c1", "name": "Phone"},
                    {**JSON, **COOKIE})[:2] == (200, {"ok": True})
    assert lan.json("POST", "/api/devices/forget", {"id": "c1"}, {**JSON, **COOKIE})[:2] == (200, {"ok": True})
    assert state["requests"][-2:] == [{"op": "rename", "id": "c1", "name": "Phone"},
                                      {"op": "forget", "id": "c1"}]
    # Junk never reaches the socket.
    before = len(state["requests"])
    assert lan.json("POST", "/api/devices/rename", {"id": "c1", "name": " "}, {**JSON, **COOKIE})[0] == 400
    assert lan.json("POST", "/api/devices/forget", {"id": 3}, {**JSON, **COOKIE})[0] == 400
    assert len(state["requests"]) == before
    state["reply"] = lambda r: {"error": "no such device"}
    status, body, _ = lan.json("POST", "/api/devices/forget", {"id": "c9"}, {**JSON, **COOKIE})
    assert status == 409 and body["error"] == "no such device"


def test_store_install_passes_status_and_body(lan, runner):
    runner["replies"][("POST", "/store/install")] = (507, {"error": "no space"})
    status, body, _ = lan.json("POST", "/api/store/install", {"app_id": "plex"}, {**JSON, **COOKIE})
    assert (status, body) == (507, {"error": "no space"})
    assert lan.json("GET", "/api/store", headers=COOKIE)[1] == {"apps": [{"id": "plex", "state": "available"}]}


def test_the_wizard_sends_the_picks_only(lan, runner):
    # ADR 0031: a page from before the sign-in code may still send a password;
    # it is dropped here, never forwarded.
    status, body, _ = lan.json("POST", "/api/household/wizard", {"apps": ["plex"], "password": "sneaky one"},
                               {**JSON, **COOKIE})
    assert status == 200 and body == {"queued": ["plex"]}
    assert ("POST", "/household/wizard", {"apps": ["plex"]}) in runner["calls"]
    assert lan.json("POST", "/api/household/wizard", {"apps": "plex"}, {**JSON, **COOKIE})[0] == 400


def test_typing_passes_only_screen_text_and_key_and_the_runners_answer(lan, runner):
    status, body, _ = lan.json("POST", "/api/type", {"screen": "tv", "text": "hi", "extra": 1},
                               {**JSON, **COOKIE})
    assert (status, body) == (200, {"sent": 1})
    assert ("POST", "/type", {"screen": "tv", "text": "hi"}) in runner["calls"]
    assert lan.json("POST", "/api/type", {"text": "hi"}, {**JSON, **COOKIE})[0] == 400
    runner["replies"][("POST", "/type")] = (409, {"error": "that screen is not taking typing right now"})
    assert lan.json("POST", "/api/type", {"screen": "tv", "key": "up"}, {**JSON, **COOKIE})[:2] == (
        409, {"error": "that screen is not taking typing right now"})
    assert lan.json("GET", "/api/typing", headers=COOKIE)[1] == {"screens": [{"screen": "tv", "title": "The TV"}]}


def test_typed_text_is_never_logged(lan, runner, capsys):
    lan.json("POST", "/api/type", {"screen": "tv", "text": "hunter2 secret"}, {**JSON, **COOKIE})
    out = capsys.readouterr()
    assert "hunter2" not in out.out + out.err


def test_bluetooth_relays_the_runners_answer_and_passes_op_and_address(lan, runner):
    # ADR 0038 amendment: the LAN page's list, pair and forget are the runner's.
    status, body, _ = lan.json("GET", "/api/bluetooth", headers=COOKIE)
    assert status == 200 and body["devices"][0]["name"] == "Pad"
    assert ("GET", "/bluetooth", None) in runner["calls"]
    assert lan.json("POST", "/api/bluetooth", {"op": "pair", "address": "AA:BB:CC:DD:EE:01"},
                    {**JSON, **COOKIE})[0] == 200
    assert ("POST", "/bluetooth", {"op": "pair", "address": "AA:BB:CC:DD:EE:01"}) in runner["calls"]
    # A scan needs no address; a junk op never reaches the runner.
    assert lan.json("POST", "/api/bluetooth", {"op": "scan"}, {**JSON, **COOKIE})[0] == 200
    assert ("POST", "/bluetooth", {"op": "scan"}) in runner["calls"]
    # A connected paired device can be disconnected, as on the TV (review).
    assert lan.json("POST", "/api/bluetooth",
                    {"op": "disconnect", "address": "AA:BB:CC:DD:EE:02"},
                    {**JSON, **COOKIE})[0] == 200
    assert ("POST", "/bluetooth", {"op": "disconnect",
                                   "address": "AA:BB:CC:DD:EE:02"}) in runner["calls"]
    assert lan.json("POST", "/api/bluetooth", {"op": "toggle"}, {**JSON, **COOKIE})[0] == 400


# --- request hygiene --------------------------------------------------------------

def test_post_needs_json_content_type(lan):
    for ctype in ("text/plain", "application/x-www-form-urlencoded"):
        assert lan.json("POST", "/api/login", {"code": CODE}, {"Content-Type": ctype})[0] == 415
    assert lan.call("POST", "/api/login", headers={})[0].status == 415
    ok = {"Content-Type": "application/json; charset=utf-8"}
    assert lan.json("POST", "/api/login", {"code": CODE}, ok)[0] == 200


def test_body_must_be_a_small_json_object(lan):
    assert lan.call("POST", "/api/login", raw=b"[1]")[0].status == 400
    assert lan.call("POST", "/api/login", raw=b"{nope")[0].status == 400
    assert lan.call("POST", "/api/login", raw=b"")[0].status == 400
    assert lan.call("POST", "/api/login", raw=b'{"code": "' + b"x" * 20000 + b'"}')[0].status == 413


def test_api_answers_have_safe_headers(lan):
    _, _, resp = lan.json("GET", "/api/me")
    assert resp.getheader("Cache-Control") == "no-store"
    assert resp.getheader("X-Content-Type-Options") == "nosniff"


def test_unknown_routes_are_404(lan):
    assert lan.json("POST", "/api/nothing", {}, {**JSON, **COOKIE})[0] == 404


# --- static files -------------------------------------------------------------------

def test_page_is_served_with_strict_headers(lan):
    resp, body = lan.call("GET", "/")
    assert resp.status == 200 and body == b"<h1>page</h1>" and resp.getheader("Content-Type").startswith("text/html")
    assert resp.getheader("X-Frame-Options") == "DENY"
    assert resp.getheader("Content-Security-Policy") == "default-src 'self'"
    assert resp.getheader("X-Content-Type-Options") == "nosniff"
    assert lan.call("GET", "/web.js")[0].status == 200


@pytest.mark.parametrize("path", ["/../web.py", "/%2e%2e/web.py", "/..%2fweb.py", "/nothing.js", "/\x00"])
def test_static_cannot_escape(lan, path):
    resp, body = lan.call("GET", path.replace("\x00", "%00"))
    assert resp.status == 404 and b"secret" not in body


# --- no secrets in logs ---------------------------------------------------------------

def test_no_secret_is_logged(lan, runner, pair_socket, capsys):
    lan.json("POST", "/api/login", {"code": CODE})
    lan.json("POST", "/api/login", {"code": "864203"})
    lan.json("GET", "/api/me", headers=COOKIE)
    lan.json("POST", "/api/pair", {"id": "d1", "pin": "4321"}, {**JSON, **COOKIE})
    lan.json("POST", "/api/signout", {}, {**JSON, **COOKIE})
    out = capsys.readouterr()
    text = out.out + out.err
    for secret in (CODE, "864203", TOKEN, "4321"):
        assert secret not in text


# --- Host check (final review I2: DNS rebinding) --------------------------------

@pytest.mark.parametrize("host", ["evil.example", "evil.example:8970", "box.lan:8970", "", "[::1]x"])
def test_a_foreign_host_name_is_refused(lan, runner, host):
    for method, path in (("GET", "/"), ("GET", "/api/me"), ("POST", "/api/login")):
        resp, _ = lan.call(method, path, {"code": CODE}, {**JSON, "Host": host})
        assert resp.status == 421, (host, method, path)
    assert login_calls(runner) == []


@pytest.mark.parametrize("host", ["127.0.0.1:8970", "10.0.0.2", "[::1]:8970", "[fe80::1]", "localhost:8970",
                                  "LocalHost", "couch.home:8970", "Box.Lan"])
def test_an_address_or_a_known_name_is_served(runner, pair_socket, tmp_path, host):
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<h1>page</h1>")
    shell = server.RunnerShell({"RUNNER_URL": runner["url"], "PAIR_SOCKET": pair_socket[1]})
    srv = web.make_server(shell, static, "127.0.0.1", 0, hosts={"couch.home", "box.lan"})
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        resp, _ = Web(srv.server_address[1], None).call("GET", "/", headers={"Host": host})
        assert resp.status == 200, host
    finally:
        srv.shutdown()
        srv.server_close()


def test_allowed_names_come_from_web_url_and_web_hosts():
    assert web.allowed_hosts({"WEB_URL": "http://Couch.Home:8970/", "WEB_HOSTS": "box.lan, tv.lan"}) == {
        "couch.home", "box.lan", "tv.lan"}
    assert web.allowed_hosts({}) == set()


# --- Get the app (M8) -----------------------------------------------------------------

def _serve(static, runner, pair_socket, **kwargs):
    shell = server.RunnerShell({"RUNNER_URL": runner["url"], "PAIR_SOCKET": pair_socket[1]})
    srv = web.make_server(shell, static, "127.0.0.1", 0, **kwargs)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield Web(srv.server_address[1], None)
    finally:
        srv.shutdown()
        srv.server_close()


def test_get_the_app_links_the_client(runner, pair_socket):
    # The Devices card gets a Get the app block above the pair hint. One client,
    # one release: the link goes to our releases page, whose four assets are the
    # Windows, macOS, Linux and Android builds (M8b). Stock Moonlight still
    # works and finds the machine by itself, so it keeps its page too.
    page = (STACK / "web" / "static" / "index.html").read_text()
    assert page.index("Get the app") < page.index('id="pair-hint"')
    assert 'href="https://moonlight-stream.org"' in page
    for name in ("Windows", "macOS", "Linux", "Android"):
        assert name in page, name
    # Phones install the APK itself now; the shortcut tip was the launcher's.
    assert "Create shortcut" not in page
    for lan in _serve(STACK / "web" / "static", runner, pair_socket):
        resp, body = lan.call("GET", "/")
        assert resp.status == 200
        assert 'href="https://github.com/citizenjc/couchdogs/releases/latest"' in body.decode()


def test_client_url_comes_from_the_environment(runner, pair_socket, tmp_path):
    # An install can point the client link at its own builds; the URL is
    # escaped into the href attribute, whatever it contains.
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text('<a href="__CLIENT_RELEASES_URL__">client</a>')
    env = {"CLIENT_RELEASES_URL": "https://example.com/dl</a>"}
    for lan in _serve(static, runner, pair_socket, client_url=web.client_url(env)):
        resp, body = lan.call("GET", "/")
        assert resp.status == 200
        assert 'href="https://example.com/dl&lt;/a&gt;"' in body.decode()
    assert web.client_url({}) == "https://github.com/citizenjc/couchdogs/releases/latest"


def test_client_url_is_only_a_web_link():
    default = "https://github.com/citizenjc/couchdogs/releases/latest"
    assert web.client_url({"CLIENT_RELEASES_URL": "javascript:alert(1)"}) == default
    assert web.client_url({"CLIENT_RELEASES_URL": "  "}) == default
    assert web.client_url({"CLIENT_RELEASES_URL": "http://builds.lan/couchdogs/"}) == "http://builds.lan/couchdogs/"


def test_store_icon_needs_signing_in_and_relays_the_type(lan):
    # ADR 0030: icons come from the runner's verified cache through this page.
    resp, _body = lan.call("GET", "/api/store/icon/plex", headers={})
    assert resp.status == 401
    resp, body = lan.call("GET", "/api/store/icon/plex", headers=COOKIE)
    assert resp.status == 200 and body == b"<svg/>"
    assert resp.getheader("Content-Type") == "image/svg+xml"
    assert lan.call("GET", "/api/store/icon/nope", headers=COOKIE)[0].status == 404
