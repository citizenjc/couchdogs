import base64
import json
import socketserver
import struct
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import dockerapi


class FakeDocker(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


@pytest.fixture
def daemon(tmp_path: Path):
    """A fake Docker API: records requests, answers from `routes`."""
    state = {"requests": [], "headers": [], "routes": {}}
    sock = tmp_path / "docker.sock"

    class Handler(BaseHTTPRequestHandler):
        def handle_any(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            state["requests"].append((self.command, self.path, body))
            state["headers"].append({k.lower(): v for k, v in self.headers.items()})
            path = self.path.split("?", 1)[0]
            status, reply = state["routes"].get((self.command, path), (200, {}))
            data = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_DELETE = handle_any

        def log_message(self, *a):
            pass

    srv = FakeDocker(str(sock), Handler)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    state["docker"] = dockerapi.Docker(str(sock))
    yield state
    srv.shutdown()
    srv.server_close()


def frame(stream: int, text: str) -> bytes:
    data = text.encode()
    return struct.pack(">BxxxL", stream, len(data)) + data


def test_create_posts_name_and_body(daemon):
    daemon["routes"][("POST", "/v1.43/containers/create")] = (201, {"Id": "abc", "Warnings": []})
    body = {"Image": "couchdogs-es-de:local", "Labels": {"couchdogs.screen": "tv"}}
    assert daemon["docker"].create("couchdogs-tv-es-de", body) == "abc"
    assert daemon["requests"] == [("POST", "/v1.43/containers/create?name=couchdogs-tv-es-de", body)]


def test_create_without_a_volume_subpath_keeps_the_old_api(daemon):
    # The TV must keep working on Docker older than 26: only a device screen's
    # create (a volume subpath) needs API 1.45.
    daemon["routes"][("POST", "/v1.43/containers/create")] = (201, {"Id": "abc"})
    body = {"Image": "couchdogs-es-de:local",
            "HostConfig": {"Mounts": [{"Type": "volume", "Source": "couchdogs-tv-run",
                                       "Target": "/run/couchdogs", "ReadOnly": False}]}}
    daemon["docker"].create("couchdogs-tv-es-de", body)
    (_, path, _), = daemon["requests"]
    assert path.startswith("/v1.43/containers/create")


def test_create_with_a_volume_subpath_uses_api_145(daemon):
    # VolumeOptions.Subpath (Engine 26+, API 1.45): an older API version would
    # drop the field and mount the whole shared volume into the screen.
    daemon["routes"][("POST", "/v1.45/containers/create")] = (201, {"Id": "abc"})
    body = {"Image": "couchdogs-screen:local",
            "HostConfig": {"Mounts": [{"Type": "volume", "Source": "couchdogs-screens",
                                       "Target": "/run/couchdogs",
                                       "VolumeOptions": {"Subpath": "d0123456789ab/run"}}]}}
    daemon["docker"].create("couchdogs-screen-d0123456789ab", body)
    (_, path, _), = daemon["requests"]
    assert path.startswith("/v1.45/containers/create")


def test_remove_never_removes_volumes(daemon):
    daemon["routes"][("DELETE", "/v1.43/containers/couchdogs-tv-es-de")] = (204, b"")
    daemon["docker"].remove("couchdogs-tv-es-de")
    (method, path, _), = daemon["requests"]
    assert method == "DELETE" and path == "/v1.43/containers/couchdogs-tv-es-de"
    assert "v=" not in path


def test_inspect_missing_is_none(daemon):
    daemon["routes"][("GET", "/v1.43/containers/nope/json")] = (404, {"message": "No such container: nope"})
    assert daemon["docker"].inspect("nope") is None


def test_inspect_returns_state(daemon):
    daemon["routes"][("GET", "/v1.43/containers/a/json")] = (200, {"State": {"Running": True}})
    assert daemon["docker"].inspect("a") == {"State": {"Running": True}}


def test_error_carries_daemon_message(daemon):
    daemon["routes"][("POST", "/v1.43/containers/a/start")] = (500, {"message": "error gathering device information"})
    with pytest.raises(dockerapi.DockerError) as e:
        daemon["docker"].start("a")
    assert e.value.status == 500 and e.value.message == "error gathering device information"


def test_start_and_stop_accept_not_modified(daemon):
    daemon["routes"][("POST", "/v1.43/containers/a/start")] = (304, b"")
    daemon["routes"][("POST", "/v1.43/containers/a/stop")] = (304, b"")
    daemon["docker"].start("a")
    daemon["docker"].stop("a")
    # Apps write their config on exit: 15 s grace by default.
    assert daemon["requests"][1][1] == "/v1.43/containers/a/stop?t=15"


def test_list_filters_labels_all_states(daemon):
    daemon["routes"][("GET", "/v1.43/containers/json")] = (200, [{"Id": "x"}])
    assert daemon["docker"].list({"couchdogs.screen": "tv"}) == [{"Id": "x"}]
    (_, path, _), = daemon["requests"]
    assert "all=1" in path
    query = parse_qs(urlsplit(path).query)
    assert json.loads(query["filters"][0]) == {"label": ["couchdogs.screen=tv"]}


def test_exec_creates_starts_and_returns_exit_code(daemon):
    daemon["routes"][("POST", "/v1.43/containers/a/exec")] = (201, {"Id": "e1"})
    daemon["routes"][("POST", "/v1.43/exec/e1/start")] = (200, frame(1, "made ") + frame(2, "node\n"))
    daemon["routes"][("GET", "/v1.43/exec/e1/json")] = (200, {"ExitCode": 3, "Running": False})
    code, out = daemon["docker"].exec("a", ["sh", "-c", "mknod x"])
    assert (code, out) == (3, "made node\n")
    (m1, p1, b1), (m2, p2, b2), (m3, p3, _) = daemon["requests"]
    assert (m1, p1) == ("POST", "/v1.43/containers/a/exec")
    assert b1["Cmd"] == ["sh", "-c", "mknod x"] and b1["User"] == "root"
    assert (m2, p2) == ("POST", "/v1.43/exec/e1/start") and b2["Detach"] is False
    assert (m3, p3) == ("GET", "/v1.43/exec/e1/json")


@pytest.mark.parametrize("info", [{"ExitCode": None, "Running": True}, {"Running": False}])
def test_exec_without_exit_code_is_a_failure(daemon, info):
    # No exit code means the command did not finish (or the daemon lost it):
    # padd must not take a pad as plugged in.
    daemon["routes"][("POST", "/v1.43/containers/a/exec")] = (201, {"Id": "e1"})
    daemon["routes"][("POST", "/v1.43/exec/e1/start")] = (200, b"")
    daemon["routes"][("GET", "/v1.43/exec/e1/json")] = (200, info)
    code, _ = daemon["docker"].exec("a", ["true"])
    assert code != 0


def test_exec_zero_exit_code(daemon):
    daemon["routes"][("POST", "/v1.43/containers/a/exec")] = (201, {"Id": "e1"})
    daemon["routes"][("POST", "/v1.43/exec/e1/start")] = (200, b"")
    daemon["routes"][("GET", "/v1.43/exec/e1/json")] = (200, {"ExitCode": 0, "Running": False})
    assert daemon["docker"].exec("a", ["true"], timeout=5)[0] == 0


def test_pull_by_digest(daemon):
    daemon["routes"][("POST", "/v1.43/images/create")] = (200, b'{"status":"Pulling"}\n{"status":"Done"}\n')
    daemon["docker"].pull("ghcr.io/x/app@sha256:" + "a" * 64)
    (_, path, _), = daemon["requests"]
    assert "fromImage=ghcr.io%2Fx%2Fapp" in path and "tag=sha256%3A" + "a" * 64 in path


def test_pull_error_in_stream_raises(daemon):
    # The daemon answers 200 and reports a failed pull inside the progress stream.
    daemon["routes"][("POST", "/v1.43/images/create")] = (200, b'{"status":"Pulling"}\n{"error":"manifest unknown"}\n')
    with pytest.raises(dockerapi.DockerError, match="manifest unknown"):
        daemon["docker"].pull("ghcr.io/x/app@sha256:" + "a" * 64)


def test_pull_reports_every_event_as_it_arrives(daemon):
    events = [
        {"status": "Pulling fs layer", "id": "aaa"},
        {"status": "Downloading", "id": "aaa", "progressDetail": {"current": 1, "total": 2}},
        {"status": "Pull complete", "id": "aaa"},
        {"status": "Status: Downloaded newer image"},
    ]
    daemon["routes"][("POST", "/v1.43/images/create")] = (
        200, b"".join(json.dumps(e).encode() + b"\n" for e in events))
    seen = []
    daemon["docker"].pull("ghcr.io/x/app@sha256:" + "a" * 64, on_event=seen.append)
    assert seen == events


def test_pull_sends_the_login_only_in_x_registry_auth(daemon):
    token = "s3cret-pat"
    auth = {"username": "couchdogs", "password": token, "serveraddress": "ghcr.io"}
    daemon["routes"][("POST", "/v1.43/images/create")] = (200, b'{"status":"ok"}\n')
    seen = []
    daemon["docker"].pull("ghcr.io/x/app@sha256:" + "a" * 64, auth=auth,
                          on_event=seen.append)
    (_, path, body), = daemon["requests"]
    headers = daemon["headers"][0]
    assert json.loads(base64.urlsafe_b64decode(headers["x-registry-auth"])) == auth
    # Nowhere else: not the URL, not a body, not another header, not the events.
    assert token not in path and body is None
    assert all(token not in value for value in headers.values())
    assert token not in json.dumps(seen)


def test_a_pull_error_never_carries_the_login(daemon):
    token = "s3cret-pat"
    auth = {"username": "couchdogs", "password": token, "serveraddress": "ghcr.io"}
    daemon["routes"][("POST", "/v1.43/images/create")] = (
        200, b'{"error":"manifest unknown","errorDetail":{"message":"manifest unknown"}}\n')
    with pytest.raises(dockerapi.DockerError) as caught:
        daemon["docker"].pull("ghcr.io/x/app@sha256:" + "a" * 64, auth=auth)
    assert "manifest unknown" in str(caught.value)
    assert token not in str(caught.value)


def test_a_pull_status_error_is_the_daemons_message(daemon):
    # A 500 is refused before the stream is read.
    daemon["routes"][("POST", "/v1.43/images/create")] = (
        500, {"message": "no space left on device"})
    with pytest.raises(dockerapi.DockerError) as caught:
        daemon["docker"].pull("ghcr.io/x/app@sha256:" + "a" * 64)
    assert str(caught.value) == "Docker: no space left on device (500)"


def test_tag_gives_the_pulled_image_our_name(daemon):
    image = "ghcr.io/x/app@sha256:" + "a" * 64
    daemon["routes"][("POST", f"/v1.43/images/{image}/tag")] = (201, {})
    daemon["docker"].tag(image, "couchdogs-app:local")
    (method, path, body), = daemon["requests"]
    assert (method, body) == ("POST", None)
    assert parse_qs(urlsplit(path).query) == {"repo": ["couchdogs-app"], "tag": ["local"]}


def test_daemon_down_raises(tmp_path):
    with pytest.raises(dockerapi.DockerError, match="not reachable"):
        dockerapi.Docker(str(tmp_path / "missing.sock")).inspect("a")


def test_image_inspect_present_and_missing(daemon):
    image = "ghcr.io/x/app@sha256:" + "a" * 64
    daemon["routes"][("GET", "/v1.43/images/couchdogs-es-de:local/json")] = (200, {"Id": "sha256:1"})
    assert daemon["docker"].image_inspect("couchdogs-es-de:local") == {"Id": "sha256:1"}
    # Any other image: the fake's default would be 200, so route the 404 explicitly.
    daemon["routes"][("GET", "/v1.43/images/ghcr.io/x/app@sha256:" + "a" * 64 + "/json")] = (
        404, {"message": "No such image"})
    assert daemon["docker"].image_inspect(image) is None


def test_remove_image_deletes_the_tag_without_force(daemon):
    # The store removes an app's image only; no force, so the daemon refuses
    # an image a container still uses.
    daemon["routes"][("DELETE", "/v1.43/images/couchdogs-es-de:local")] = (200, b"[]")
    daemon["docker"].remove_image("couchdogs-es-de:local")
    (method, path, _), = daemon["requests"]
    assert (method, path) == ("DELETE", "/v1.43/images/couchdogs-es-de:local")
    assert "force=" not in path


def test_restart_waits_for_the_grace(daemon):
    daemon["routes"][("POST", "/v1.43/containers/couchdogs-screen-tv-1/restart")] = (204, b"")
    daemon["docker"].restart("couchdogs-screen-tv-1")
    (method, path, _), = daemon["requests"]
    assert (method, path) == ("POST", "/v1.43/containers/couchdogs-screen-tv-1/restart?t=15")


def test_pause_and_unpause_post_to_the_container(daemon):
    daemon["routes"][("POST", "/v1.43/containers/a/pause")] = (204, b"")
    daemon["routes"][("POST", "/v1.43/containers/a/unpause")] = (204, b"")
    daemon["docker"].pause("a")
    daemon["docker"].unpause("a")
    assert [(r[0], r[1]) for r in daemon["requests"]] == [
        ("POST", "/v1.43/containers/a/pause"),
        ("POST", "/v1.43/containers/a/unpause"),
    ]


def test_unpause_of_a_running_container_raises(daemon):
    # The daemon refuses unpause on a container that is not paused (and pause
    # on one that already is): the runner reads the state first, and an error
    # is logged rather than lost.
    daemon["routes"][("POST", "/v1.43/containers/a/unpause")] = (
        500, {"message": "Container a is not paused"})
    with pytest.raises(dockerapi.DockerError) as e:
        daemon["docker"].unpause("a")
    assert e.value.status == 500 and "not paused" in e.value.message
