"""Minimal client for Wolf's API on its unix socket (direct mode, ADR 0008).

Wolf's session list holds the stream's encryption keys: callers pass on only
the fields they need and never log replies.
"""
import http.client
import json
import socket

TIMEOUT = 10


class WolfError(Exception):
    pass


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def call(sock_path: str, path: str, body: dict | None = None, timeout: float = TIMEOUT) -> dict:
    """GET (body None) or POST a JSON body; the reply must say success."""
    conn = _UnixConnection(sock_path, timeout)
    try:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        conn.request("POST" if data else "GET", f"/api/v1/{path}", body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
    except OSError as e:
        raise WolfError(f"Wolf is not reachable ({e.__class__.__name__})") from e
    finally:
        conn.close()
    try:
        reply = json.loads(raw)
    except ValueError:
        raise WolfError(f"Wolf answered {resp.status} to {path} without JSON") from None
    if resp.status != 200 or not reply.get("success", False):
        raise WolfError(f"Wolf refused {path}: {reply.get('error', resp.status)}")
    return reply
