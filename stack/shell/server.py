#!/usr/bin/env python3
"""Couchdogs shell backend (ADR 0010, 0013).

Serves the home screen page to the kiosk on 127.0.0.1 and passes the page's
calls to the runner's internal API at RUNNER_URL:

  GET  /api/home                            {"apps": [{id, title, icon, running, front, shown}], "errors"?: [...]}
  POST /api/launch {app_id, confirm_stop?}  {"started"} | {"front"} | {"needs_stop": [ids]}
                                            (ask, then send again with confirm_stop: true)
  POST /api/stop   {app_id}                 the runner's answer
  POST /api/home                            shell in front, apps keep running (the
                                            start card's Back); the runner's state
"""
import json
import mimetypes
import os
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
# Python's table has no font types; the brand font is .ttf.
mimetypes.add_type("font/ttf", ".ttf")


class ShellError(Exception):
    pass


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

    def go_home(self) -> dict:
        return self._runner("POST", "/home", {})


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

        def api(self, call) -> None:
            try:
                self.reply(200, call())
            except ShellError as e:
                self.reply(400, {"error": str(e)})
            except Exception as e:  # an unexpected reply; the page must still hear about it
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
            if self.path == "/api/home":  # no body needed
                return self.api(shell.go_home)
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
    srv = make_server(RunnerShell(env), web, "127.0.0.1", port)
    print(f"shell: serving {web} on 127.0.0.1:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
