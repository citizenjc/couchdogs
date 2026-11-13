#!/usr/bin/env python3
"""Couchdogs TV supervisor (ADR 0006): keeps a stream on the TV.

Each cycle ends any old Wolf session, then streams. When the stream ends, the
next cycle starts. Never resume an old session: resuming triggered Wolf's
memory runaway.

Moonlight's `stream` exits after a clean end, but after an error it shows a
dialog and waits for someone to dismiss it, so the TV would sit on that
dialog. A stream therefore also counts as ended when Moonlight logs an error
and is still running END_GRACE seconds later.

With TV_MODE=direct the same loop runs direct.py instead of Moonlight: Wolf
hands the frames over unencoded and this container draws them (ADR 0008).

With TV_CONTROL_TOKEN set, a small HTTP API lets Home Assistant restart the
stream: POST /restart, GET /status, both with "Authorization: Bearer <token>".
"""
import hmac
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from direct import Direct

# Moonlight log line that means the stream is over (checked in moonlight-qt
# 6.2: errors go through a dialog and are logged as "Qt Critical"). Not
# "Global video stats": Moonlight also prints it when it rebuilds the decoder
# in the middle of a healthy stream.
ERROR = "Qt Critical"
MIN_TOKEN = 16


def log(msg: str) -> None:
    print(f"supervisor: {msg}", flush=True)


class Supervisor:
    def __init__(self, env: dict):
        self.moonlight = env.get("MOONLIGHT", "moonlight")
        self.host = env.get("WOLF_HOST", "127.0.0.1")
        self.app = env.get("TV_APP", "Wolf UI")
        self.resolution = env.get("TV_RESOLUTION", "1920x1080")
        self.fps = env.get("TV_FPS", "60")
        self.sleep = float(env.get("SLEEP", "5"))  # let Wolf tear the old session down
        self.wolf_wait = int(env.get("WOLF_WAIT", "60"))
        self.end_grace = float(env.get("END_GRACE", "10"))
        self.short_stream = float(env.get("SHORT_STREAM", "30"))
        self.retry_min = float(env.get("RETRY_MIN", "5"))
        self.retry_max = float(env.get("RETRY_MAX", "60"))
        mode = env.get("TV_MODE", "moonlight")
        if mode not in ("moonlight", "direct"):
            log(f"TV_MODE={mode!r} unknown, using moonlight")
            mode = "moonlight"
        self.mode = mode
        self.direct = Direct(env) if mode == "direct" else None
        self.stopped = threading.Event()
        self.restart = threading.Event()  # a pending restart request
        self.state = "starting"
        self.streams = 0
        self.since = time.time()

    def set_state(self, state: str) -> None:
        self.state, self.since = state, time.time()

    @property
    def stopping(self) -> bool:
        return self.stopped.is_set()

    def stop(self, *_):
        self.stopped.set()

    def request_restart(self) -> None:
        log("restart requested")
        self.restart.set()

    def pause(self, seconds: float, restartable: bool = False) -> None:
        # A stop always cuts the pause short; a restart request only where it
        # is safe (never the wait that lets Wolf tear a session down). A
        # request that arrives in an uncut pause stays pending.
        end = time.monotonic() + seconds
        while not self.stopping and not (restartable and self.restart.is_set()):
            left = end - time.monotonic()
            if left <= 0:
                return
            self.stopped.wait(min(left, 0.2))

    def wait_for_wolf(self) -> None:
        # Compose starts us right after Wolf's container, before Wolf listens.
        self.set_state("waiting for wolf")
        for _ in range(self.wolf_wait):
            if self.direct:
                if self.direct.ready():
                    return
                self.pause(1)
                if self.stopping:
                    return
                continue
            try:
                socket.create_connection((self.host, 47989), timeout=1).close()
                return
            except OSError:
                self.pause(1)
                if self.stopping:
                    return

    def quit_session(self, timeout: float = 15) -> None:
        self.set_state("quitting old session")
        if self.direct:
            self.direct.cleanup()
            return
        try:
            r = subprocess.run([self.moonlight, "quit", self.host], timeout=timeout)
            ok = r.returncode == 0
        except subprocess.TimeoutExpired:
            ok = False
        print("quit: old session ended" if ok else "quit: no session", flush=True)

    def stream(self) -> bool:
        """Run one stream; True if it was ended by a restart request or a stop."""
        if self.direct:
            self.restart.clear()
            self.streams += 1
            self.set_state("streaming")
            requested = self.direct.stream(self.stopped, self.restart)
            log("direct cycle ended")
            return requested
        cmd = [self.moonlight, "stream", self.host, self.app,
               "--resolution", self.resolution, "--fps", self.fps, "--performance-overlay"]
        self.restart.clear()  # this new stream answers any pending request
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace")
        self.streams += 1
        self.set_state("streaming")
        ended_at: list[float] = []

        def read():
            assert proc.stdout
            for line in proc.stdout:
                sys.stdout.write(line)
                sys.stdout.flush()
                if not ended_at and ERROR in line:
                    ended_at.append(time.monotonic())

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        requested = False
        while proc.poll() is None:
            if self.stopping or self.restart.is_set():
                requested = True
                break
            self.stopped.wait(0.2)
            if ended_at and time.monotonic() - ended_at[0] > self.end_grace:
                log("stream ended but Moonlight is still open (error dialog); closing it")
                break
        if proc.poll() is None:
            proc.terminate()  # Moonlight ends its session cleanly on SIGTERM
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        reader.join(timeout=2)
        log(f"stream ended (exit {proc.returncode})")
        return requested

    def run(self) -> None:
        backoff = 0.0
        while not self.stopping:
            self.wait_for_wolf()
            if self.stopping:
                break
            self.quit_session()
            self.pause(self.sleep)
            if self.stopping:
                break
            started = time.monotonic()
            requested = self.stream()
            if self.stopping:
                # Leave Wolf clean. A quit takes about 3.5 s on the real
                # host; Moonlight's 5 s plus this stay inside compose's 15 s
                # stop grace period.
                self.quit_session(timeout=8)
                break
            if requested or time.monotonic() - started >= self.short_stream:
                backoff = 0.0
                continue
            backoff = min(max(backoff * 2, self.retry_min), self.retry_max)
            self.set_state("backing off")
            log(f"stream ended quickly; retry in {backoff:g}s")
            self.pause(backoff, restartable=True)
        self.set_state("stopped")
        log("stopped")


def serve_control(sup: Supervisor, env: dict) -> None:
    token = env.get("TV_CONTROL_TOKEN", "")
    if not token:
        log("control: off (set TV_CONTROL_TOKEN to enable)")
        return
    if len(token) < MIN_TOKEN:
        log(f"control: off, TV_CONTROL_TOKEN is too short (at least {MIN_TOKEN} characters)")
        return
    expected = f"Bearer {token}".encode()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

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
                self.reply(200, {"state": sup.state, "since": int(sup.since), "streams": sup.streams})
            else:
                self.reply(404, {"error": "not found"})

        def do_POST(self):
            if not self.allowed():
                return
            if self.path == "/restart":
                sup.request_restart()
                self.reply(202, {"restarting": True})
            else:
                self.reply(404, {"error": "not found"})

        def log_message(self, fmt, *args):  # one short line, never headers (the token)
            log(f"control: {self.command} {self.path.split('?')[0]} from {self.client_address[0]}")

    bind = env.get("TV_CONTROL_BIND", "0.0.0.0")
    port = int(env.get("TV_CONTROL_PORT", "8960"))
    server = ThreadingHTTPServer((bind, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log(f"control: listening on {bind}:{port}")


def main() -> None:
    env = dict(os.environ)
    sup = Supervisor(env)
    log(f"mode: {sup.mode}")
    signal.signal(signal.SIGTERM, sup.stop)
    signal.signal(signal.SIGINT, sup.stop)
    serve_control(sup, env)
    sup.run()


if __name__ == "__main__":
    main()
