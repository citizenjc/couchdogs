#!/usr/bin/env python3
"""The runner's HTTP side: the shell's API, Home Assistant control, the 1 s loop.

Internal API, for the shell and padd inside the compose network (not
published, no token):

  GET  /home                          the apps for the page (Runner.state)
  POST /home                          shell in front (Guide, from padd)
  POST /launch {app_id, confirm_stop?}  {"started"} | {"front"} | {"needs_stop": [ids]}
  POST /stop   {app_id}               the apps after the stop

Control API for Home Assistant (ADR 0006 semantics, carried over from the TV
supervisor as ADR 0013 says): only when TV_CONTROL_TOKEN is set and at least
MIN_TOKEN characters, every call with "Authorization: Bearer <token>",
published on TV_CONTROL_PORT:

  GET  /status       {"front", "apps_running", "screen": "up" | "down"}
  POST /restart      restart the screen container (202)
  POST /home         shell in front
  POST /stop-front   stop the app in front (202; stopping waits up to 15 s
                     for the app to write its config, longer than Home
                     Assistant waits for an answer)

A RunnerError is something to tell the person on the couch: 400 with
{"error": message}. Anything else is a bug: 500, traceback in the log.
"""
import hmac
import json
import os
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from dockerapi import Docker, DockerError
from focus import Screen
from runner import PaddClient, Runner, RunnerError, log

MIN_TOKEN = 16
SCREEN_CONTAINER = "couchdogs-screen-tv-1"  # compose project couchdogs, service screen-tv
RECONCILE_EVERY = 1.0  # s
MAX_BODY = 64 * 1024


def reconcile_forever(runner: Runner, stop: threading.Event, every: float = RECONCILE_EVERY):
    """Call runner.reconcile() every `every` s until `stop` is set.

    This loop brings the TV back to the shell when an app dies, so no error
    may end it: log and try again on the next tick.
    """
    while not stop.wait(every):
        try:
            runner.reconcile()
        except Exception:  # noqa: BLE001
            log("reconcile failed, retrying in 1 s:\n" + traceback.format_exc().rstrip())


class _Handler(BaseHTTPRequestHandler):
    def reply(self, code: int, body: dict):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def body(self) -> dict | None:
        """The JSON object sent, or None after answering 400."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 <= length <= MAX_BODY:  # -1 would read until the client closes
                raise ValueError("bad Content-Length")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("not an object")
            return body
        except ValueError:
            self.reply(400, {"error": 'expected {"app_id": ...}'})
            return None

    def call(self, fn, code: int = 200):
        try:
            self.reply(code, fn())
        except RunnerError as e:
            self.reply(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001  the caller must still hear about it
            traceback.print_exc()
            self.reply(500, {"error": f"internal error ({e.__class__.__name__}), see the runner log"})


def make_api(runner: Runner, host: str, port: int) -> ThreadingHTTPServer:
    class Handler(_Handler):
        def do_GET(self):
            if self.path == "/home":
                return self.call(runner.state)
            self.reply(404, {"error": "not found"})

        def do_POST(self):
            if self.path == "/home":  # no body needed
                return self.call(runner.go_home)
            if self.path not in ("/launch", "/stop"):
                return self.reply(404, {"error": "not found"})
            body = self.body()
            if body is None:
                return
            app_id = body.get("app_id")
            if not isinstance(app_id, (str, int)) or isinstance(app_id, bool) or app_id == "":
                return self.reply(400, {"error": 'expected {"app_id": ...}'})
            if self.path == "/launch":
                confirm = body.get("confirm_stop") is True
                return self.call(lambda: runner.launch(str(app_id), confirm_stop=confirm))
            self.call(lambda: runner.stop(str(app_id)))

        def log_message(self, fmt, *args):
            # The page polls GET /home every few seconds: log only actions.
            if self.command != "GET":
                log(f"api: {self.command} {self.path.split('?')[0]}")

    return ThreadingHTTPServer((host, port), Handler)


def _in_background(what: str, fn):
    def run():
        try:
            fn()
        except Exception as e:  # noqa: BLE001  nobody waits for the answer: log it
            log(f"control: {what} failed: {e}")
    threading.Thread(target=run, daemon=True).start()


def make_control(runner: Runner, docker: Docker, env) -> ThreadingHTTPServer | None:
    """The Home Assistant API, or None (nothing listening) without a usable token."""
    token = env.get("TV_CONTROL_TOKEN", "")
    if not token:
        log("control: off (set TV_CONTROL_TOKEN to enable)")
        return None
    if len(token) < MIN_TOKEN:
        log(f"control: off, TV_CONTROL_TOKEN is too short (at least {MIN_TOKEN} characters)")
        return None
    expected = f"Bearer {token}".encode()

    def status() -> dict:
        running = [a["id"] for a in runner.state()["apps"] if a["running"]]
        return {"front": runner.front(), "apps_running": running,
                "screen": "up" if runner.screen.ready() else "down"}

    def restart() -> dict:
        _in_background("restart", lambda: docker.restart(SCREEN_CONTAINER))
        return {"restarting": SCREEN_CONTAINER}

    def home() -> dict:
        runner.go_home()
        return status()

    class Handler(_Handler):
        def allowed(self) -> bool:
            got = self.headers.get("Authorization", "").encode()
            if hmac.compare_digest(got, expected):
                return True
            self.reply(401, {"error": "unauthorized"})
            return False

        def do_GET(self):
            if not self.allowed():
                return
            if self.path == "/status":
                return self.call(status)
            self.reply(404, {"error": "not found"})

        def do_POST(self):
            if not self.allowed():
                return
            if self.path == "/restart":
                return self.call(restart, 202)
            if self.path == "/home":
                return self.call(home)
            if self.path == "/stop-front":
                front = runner.front()
                if front is None:
                    return self.reply(200, {"stopping": None})
                _in_background(f"stop {front}", lambda: runner.stop(front))
                return self.reply(202, {"stopping": front})
            self.reply(404, {"error": "not found"})

        def log_message(self, fmt, *args):  # one short line, never headers (the token)
            log(f"control: {self.command} {self.path.split('?')[0]} from {self.client_address[0]}")

    bind = env.get("TV_CONTROL_BIND", "0.0.0.0")
    port = int(env.get("TV_CONTROL_PORT", "8960"))
    server = ThreadingHTTPServer((bind, port), Handler)
    log(f"control: listening on {bind}:{server.server_address[1]}")
    return server


def main():
    env = dict(os.environ)
    docker = Docker()
    try:
        runner = Runner(env, docker, Screen(env.get("DISPLAY") or ":0"),
                        PaddClient(env.get("PADD_URL") or "http://padd:8990"))
    except RunnerError as e:
        log(f"cannot start: {e}")
        sys.exit(2)
    control = make_control(runner, docker, env)
    if control is not None:
        threading.Thread(target=control.serve_forever, daemon=True).start()
    threading.Thread(target=reconcile_forever, args=(runner, threading.Event()), daemon=True).start()
    port = int(env.get("RUNNER_PORT", "8980"))
    log(f"api: listening on 0.0.0.0:{port}")
    make_api(runner, "0.0.0.0", port).serve_forever()


if __name__ == "__main__":
    main()
