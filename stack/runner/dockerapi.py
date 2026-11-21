"""A small Docker Engine API client over the daemon's unix socket.

Only what the runner needs to start, stop, freeze and look at app containers,
on the standard library (no docker-py in the runner image). Containers are
removed without their volumes, ever: app data and saves live in them or in
bind mounts, and the runner must never delete user data.
"""
# Annotations stay text: Docker.list would otherwise shadow list[...] in the class.
from __future__ import annotations

import base64
import http.client
import json
import socket
import struct
from typing import Callable
from urllib.parse import quote, urlencode

API = "/v1.43"
# Engine 26+ (API 1.45) is the first that understands a volume subpath: a
# device screen's socket dir inside the one shared volume. Sent with an older
# API version the field would be dropped and the whole volume mounted into
# every screen, so only creates that carry a subpath ask for 1.45. Everything
# else stays on 1.43, or an older host would lose the TV's apps too.
API_SUBPATH = "/v1.45"
TIMEOUT = 30
LONG_TIMEOUT = 600  # create and pull: a first pull or a slow disk can take minutes
STOP_GRACE = 15  # apps write their config on exit


class DockerError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"Docker: {message} ({status})" if status else f"Docker: {message}")
        self.status = status
        self.message = message


class _UnixConnection(http.client.HTTPConnection):
    # Same idea as stack/shell/server.py: HTTP over AF_UNIX.
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def _demux(raw: bytes) -> str:
    """stdout and stderr of a non-TTY exec, in order.

    Docker frames each chunk: 1 byte stream, 3 bytes zero, 4 bytes length.
    """
    out, i = [], 0
    while i + 8 <= len(raw):
        _, size = struct.unpack(">BxxxL", raw[i:i + 8])
        out.append(raw[i + 8:i + 8 + size])
        i += 8 + size
    return b"".join(out).decode(errors="replace")


def _split_image(image: str) -> tuple[str, str]:
    """`repo@sha256:x` -> (repo, sha256:x); `repo:tag` -> (repo, tag)."""
    if "@" in image:
        repo, digest = image.split("@", 1)
        return repo, digest
    repo, sep, tag = image.rpartition(":")
    if sep and "/" not in tag:
        return repo, tag
    return image, "latest"


def _message(raw: bytes, reason: str) -> str:
    """The daemon's own error text, or the HTTP reason."""
    try:
        return json.loads(raw).get("message") or raw.decode(errors="replace")
    except (ValueError, AttributeError):
        return raw.decode(errors="replace").strip() or reason


def _event(line: bytes) -> dict | None:
    """One JSON object from the daemon's newline-delimited progress stream."""
    try:
        event = json.loads(line)
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


class Docker:
    def __init__(self, socket: str = "/var/run/docker.sock"):
        self.socket = socket

    def _request(self, method: str, path: str, body=None, timeout: float = TIMEOUT,
                 ok: tuple[int, ...] = (200, 201, 204),
                 api: str = API) -> tuple[int, bytes]:
        conn = _UnixConnection(self.socket, timeout)
        try:
            data = json.dumps(body).encode() if body is not None else None
            headers = {"Content-Type": "application/json"} if data is not None else {}
            conn.request(method, api + path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        except OSError as e:
            raise DockerError(0, f"daemon not reachable at {self.socket} ({e.__class__.__name__})") from e
        finally:
            conn.close()
        if resp.status not in ok:
            raise DockerError(resp.status, _message(raw, resp.reason))
        return resp.status, raw

    def _json(self, method: str, path: str, body=None, **kw):
        _, raw = self._request(method, path, body, **kw)
        return json.loads(raw) if raw else {}

    def list(self, labels: dict[str, str]) -> list[dict]:
        """Containers with all these labels, running or not."""
        filters = json.dumps({"label": [f"{k}={v}" for k, v in labels.items()]})
        return self._json("GET", "/containers/json?" + urlencode({"all": 1, "filters": filters}))

    def inspect(self, name: str) -> dict | None:
        try:
            return self._json("GET", f"/containers/{quote(name)}/json")
        except DockerError as e:
            if e.status == 404:
                return None
            raise

    def image_inspect(self, image: str) -> dict | None:
        """The local image, or None when it has to be pulled first."""
        try:
            # ':' and '@' stay as they are: the daemon reads `name:tag` and `name@sha256:...` in the path.
            return self._json("GET", f"/images/{quote(image, safe='/:@')}/json")
        except DockerError as e:
            if e.status == 404:
                return None
            raise

    def remove_image(self, image: str):
        """Remove the local image (and its tag) for the store's Remove.

        Not forced: an image a container still uses is refused by the daemon,
        which is the answer the household wants. The store only calls this
        after it checked that nothing runs and no install is in flight.
        """
        # ':' and '@' stay as they are, as in image_inspect.
        self._request("DELETE", f"/images/{quote(image, safe='/:@')}")

    @staticmethod
    def _needs_subpath_api(body: dict) -> bool:
        mounts = (body.get("HostConfig") or {}).get("Mounts") or []
        return any((m.get("VolumeOptions") or {}).get("Subpath") for m in mounts)

    def create(self, name: str, body: dict) -> str:
        api = API_SUBPATH if self._needs_subpath_api(body) else API
        reply = self._json("POST", "/containers/create?" + urlencode({"name": name}), body,
                           timeout=LONG_TIMEOUT, api=api)
        return reply["Id"]

    def start(self, name: str):
        # 304: already running.
        self._request("POST", f"/containers/{quote(name)}/start", ok=(204, 304))

    def stop(self, name: str, timeout: int = STOP_GRACE):
        # 304: already stopped. The HTTP wait covers the grace period plus the kill.
        self._request("POST", f"/containers/{quote(name)}/stop?t={timeout}",
                      timeout=timeout + TIMEOUT, ok=(204, 304))

    def pause(self, name: str):
        """Freezes every process in the container (the cgroup freezer, ADR 0037).

        The daemon refuses it (500) for a container that is already paused or
        not running, so the runner reads the container's state first.
        """
        self._request("POST", f"/containers/{quote(name)}/pause", ok=(204,))

    def unpause(self, name: str):
        """Lets a frozen container run again; refused (500) unless it is paused."""
        self._request("POST", f"/containers/{quote(name)}/unpause", ok=(204,))

    def restart(self, name: str, timeout: int = STOP_GRACE):
        # Stop (with the grace) and start again; the HTTP wait covers both.
        self._request("POST", f"/containers/{quote(name)}/restart?t={timeout}",
                      timeout=timeout + TIMEOUT, ok=(204,))

    def remove(self, name: str):
        # Never `v=1`: anonymous volumes may hold user data.
        self._request("DELETE", f"/containers/{quote(name)}", ok=(204,))

    def exec(self, name: str, cmd: list[str], user: str = "root",
             timeout: float = TIMEOUT) -> tuple[int, str]:
        """Run `cmd` in the container; its exit code and output.

        `timeout` bounds each API call (padd plugs pads in under its router
        lock, so it waits seconds, not the default 30). An exec without an
        exit code (still running, or lost by the daemon) counts as failed: -1.
        """
        created = self._json("POST", f"/containers/{quote(name)}/exec", {
            "Cmd": cmd, "User": user, "AttachStdout": True, "AttachStderr": True, "Tty": False,
        }, timeout=timeout)
        exec_id = created["Id"]
        # Not detached: the reply is the output stream, closed when the command ends.
        _, raw = self._request("POST", f"/exec/{exec_id}/start", {"Detach": False, "Tty": False},
                               timeout=timeout)
        info = self._json("GET", f"/exec/{exec_id}/json", timeout=timeout)
        code = info.get("ExitCode")
        return (code if isinstance(code, int) else -1), _demux(raw)

    def pull(self, image: str, auth: dict | None = None,
             on_event: Callable[[dict], None] | None = None) -> None:
        """Pull a tag or a digest, reporting the daemon's progress as it comes.

        The registry login, when there is one, travels in X-Registry-Auth and
        nowhere else: not the URL, not an event, not an error text.

        The daemon answers 200 and then streams newline-delimited JSON; a
        failed pull is an `error` object inside that stream, not the status.
        """
        repo, tag = _split_image(image)
        headers = {}
        if auth is not None:
            # urlsafe base64 of the JSON payload, which is what the Engine
            # decodes; padding included, as the docker CLI sends it.
            headers["X-Registry-Auth"] = base64.urlsafe_b64encode(
                json.dumps(auth).encode()).decode()
        conn = _UnixConnection(self.socket, LONG_TIMEOUT)
        try:
            conn.request("POST", API + "/images/create?"
                         + urlencode({"fromImage": repo, "tag": tag}), headers=headers)
            resp = conn.getresponse()
            if resp.status != 200:
                raw = resp.read()
                raise DockerError(resp.status, _message(raw, resp.reason))
            while True:
                line = resp.readline()
                if not line:
                    break
                event = _event(line)
                if event is None:
                    continue
                if on_event is not None:
                    on_event(event)
                if event.get("error"):
                    raise DockerError(500, f"pull {repo}: {event['error']}")
        except OSError as e:
            raise DockerError(0, f"pull failed ({e.__class__.__name__})") from e
        finally:
            conn.close()

    def tag(self, image: str, repo_tag: str) -> None:
        """Give a local image another name (POST /images/<name>/tag)."""
        repo, tag = _split_image(repo_tag)
        self._request("POST", f"/images/{quote(image, safe='/:@')}/tag?"
                      + urlencode({"repo": repo, "tag": tag}), ok=(201,))
