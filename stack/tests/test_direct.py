"""Direct mode (ADR 0008) through the real supervisor, against a fake Wolf API."""
import json
import os
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from conftest import STACK

SUPERVISOR = STACK / "tv/supervisor.py"
sys.path.insert(0, str(STACK / "tv"))
import direct  # noqa: E402

TV_CLIENT = "8822"
APPS = [{"title": "Wolf UI", "id": "134"}, {"title": "Test ball", "id": "249"}]


class FakeWolf(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path: Path, run_dir: Path):
        self.calls: list[tuple[str, dict | None]] = []
        # Like Wolf: a session has no "session_id" field, its id is client_id.
        self.sessions: list[dict] = [{"client_id": TV_CLIENT, "aes_key": "SECRET"}, {"client_id": "600"}]
        self.run_dir = run_dir
        self.open_sockets = True
        self.next_id = 1000
        self.started: str | None = None
        # Wolf matches pings only once the session is registered: drop the
        # first one on each port, like a ping that arrives too early.
        self.pings = {"video": socket.socket(socket.AF_INET, socket.SOCK_DGRAM),
                      "audio": socket.socket(socket.AF_INET, socket.SOCK_DGRAM)}
        self.got: dict[str, int] = {"video": 0, "audio": 0}
        for kind, s in self.pings.items():
            s.bind(("127.0.0.1", 0))
            threading.Thread(target=self.ping_loop, args=(kind, s), daemon=True).start()
        super().__init__(str(path), Handler)

    def ping_loop(self, kind: str, s: socket.socket) -> None:
        while True:
            try:
                s.recvfrom(64)
            except OSError:
                return
            self.got[kind] += 1
            if self.got[kind] >= 2 and self.started and self.open_sockets:
                (self.run_dir / f"couchdogs-tv-{self.started}-{kind}.sock").touch()

    def paths(self) -> list[str]:
        return [c[0] for c in self.calls]


class Handler(BaseHTTPRequestHandler):
    def address_string(self):
        return "fake"

    def reply(self, body: dict, code: int = 200):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        w: FakeWolf = self.server
        path = self.path.removeprefix("/api/v1/")
        w.calls.append((path, None))
        if path == "apps":
            self.reply({"success": True, "apps": APPS})
        elif path == "sessions":
            self.reply({"success": True, "sessions": w.sessions})
        elif path == "clients":
            self.reply({"success": True, "clients": [{"client_id": TV_CLIENT, "app_state_folder": TV_CLIENT,
                                                      "settings": {"run_uid": 1000}}]})
        else:
            self.reply({"success": False, "error": "nope"}, 404)

    def do_POST(self):
        w: FakeWolf = self.server
        path = self.path.removeprefix("/api/v1/")
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        w.calls.append((path, body))
        if path in ("sessions/stop", "sessions/start", "sessions/input") and not body["session_id"].isdigit():
            # Wolf's API dies on stoul here (the whole Wolf process restarts).
            w.crashed = True
            self.connection.close()
            return
        if path == "sessions/add":
            w.next_id += 1
            # A paired client's session id is its client id; otherwise random.
            sid = body.get("client_id") or str(w.next_id)
            w.sessions.append({"client_id": sid})
            self.reply({"success": True, "session_id": sid})
        elif path == "sessions/start":
            w.started = body["session_id"]
            self.reply({"success": True})
        elif path == "sessions/stop":
            w.sessions = [s for s in w.sessions if s["client_id"] != body["session_id"]]
            self.reply({"success": True})
        else:
            self.reply({"success": True})

    def log_message(self, *a):
        pass


@pytest.fixture
def wolf(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    sock = Path(f"/home/paseo/.tmp/fw-{os.getpid()}-{time.monotonic_ns()}.sock") \
        if len(str(tmp_path)) > 80 else tmp_path / "wolf.sock"  # AF_UNIX path limit
    sock.parent.mkdir(parents=True, exist_ok=True)
    server = FakeWolf(sock, run_dir)
    server.crashed = False
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    assert not server.crashed, "an invalid session id reached Wolf"
    for s in server.pings.values():
        s.close()
    server.shutdown()
    server.server_close()
    sock.unlink(missing_ok=True)


def fake_tool(tmp_path: Path, name: str, body: str) -> Path:
    log = tmp_path / f"{name}.log"
    f = tmp_path / name
    f.write_text(f'#!/bin/bash\necho "$*" >> {log}\ntrap "echo term >> {log}; exit 0" TERM\n{body}\n')
    f.chmod(0o755)
    return log


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start(tmp_path: Path, wolf: FakeWolf, **env: str) -> subprocess.Popen:
    full = {
        "PATH": os.environ["PATH"], "TV_MODE": "direct",
        "WOLF_SOCKET": wolf.server_address, "WOLF_RUN_DIR": str(wolf.run_dir),
        "TV_DIRECT_STATE": str(tmp_path / "direct-session"),
        "GST_LAUNCH": str(tmp_path / "gst"), "PADBRIDGE": str(tmp_path / "bridge"),
        "TV_VIDEO_PORT": str(free_udp_port()), "TV_AUDIO_PORT": str(free_udp_port()),
        "WOLF_VIDEO_PING_PORT": str(wolf.pings["video"].getsockname()[1]),
        "WOLF_AUDIO_PING_PORT": str(wolf.pings["audio"].getsockname()[1]),
        "SLEEP": "0", "WOLF_WAIT": "5", "SHORT_STREAM": "0", "RETRY_MIN": "0.1", "RETRY_MAX": "0.2",
        "SOCKET_WAIT": "1", **env,
    }
    out = (tmp_path / "out").open("w")
    return subprocess.Popen([sys.executable, str(SUPERVISOR)], env=full, stdout=out, stderr=subprocess.STDOUT)


def wait_for(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def stop(proc: subprocess.Popen) -> int:
    proc.send_signal(signal.SIGTERM)
    return proc.wait(timeout=15)


def test_direct_cycle_with_tv_client(tmp_path, wolf):
    gst = fake_tool(tmp_path, "gst", "sleep 30 & wait")
    bridge = fake_tool(tmp_path, "bridge", "sleep 30 & wait")
    proc = start(tmp_path, wolf, TV_CLIENT_ID=TV_CLIENT)
    try:
        assert wait_for(lambda: bridge.exists() and gst.exists())
    finally:
        assert stop(proc) == 0
    paths = wolf.paths()
    # The TV client's old session is ended first, the handheld's is left alone.
    stops = [b["session_id"] for p, b in wolf.calls if p == "sessions/stop"]
    assert stops[0] == TV_CLIENT and "600" not in stops and "500" not in stops
    add = next(b for p, b in wolf.calls if p == "sessions/add")
    assert add["app_id"] == "134" and add["client_id"] == TV_CLIENT
    assert add["client_settings"] == {"run_uid": 1000}
    # Wolf hands an RTSP SETUP to the first session whose rtsp_fake_ip equals
    # the request's (empty) address: an empty one stole the handheld's stream.
    ip = add["rtsp_fake_ip"].split(".")
    assert len(ip) == 4 and all(0 <= int(p) <= 255 for p in ip)
    start_v = next(b for p, b in wolf.calls if p == "sessions/start")["video_session"]
    pl = start_v["rtp_secret_payload"]
    assert pl != [1] * 16 and len(pl) == 16 and all(33 <= c <= 126 for c in pl)
    assert (add["video_width"], add["video_height"], add["video_refresh_rate"]) == (1920, 1080, 60)
    sid = TV_CLIENT
    assert paths.index("sessions/add") < paths.index("sessions/start")
    start_body = next(b for p, b in wolf.calls if p == "sessions/start")
    assert f"socket-path=/run/user/wolf/couchdogs-tv-{sid}-video.sock" in start_body["video_session"]["gst_pipeline"]
    assert "format=BGRx" in start_body["video_session"]["gst_pipeline"]
    # unixfdsink rejects buffers it did not allocate: the last converter must
    # always convert, whatever format Wolf's pulse source picked.
    assert "audio/x-raw,format=F64LE ! audioconvert ! audio/x-raw,format=S32LE ! unixfdsink" \
        in start_body["audio_session"]["gst_pipeline"]
    # Our session is stopped on exit, sockets and state removed.
    assert sid in stops
    assert not list(wolf.run_dir.iterdir())
    assert not (tmp_path / "direct-session").exists()
    gst_args = gst.read_text().splitlines()
    assert f"socket-path={wolf.run_dir}/couchdogs-tv-{sid}-video.sock" in gst_args[0]
    assert "kmssink force-modesetting=true sync=false" in gst_args[0]
    assert "alsasink device=default" in gst_args[0]
    assert gst_args[-1] == "term"
    assert bridge.read_text().splitlines() == [sid, "term"]
    out = (tmp_path / "out").read_text()
    assert "SECRET" not in out


def test_receiver_exit_starts_new_cycle(tmp_path, wolf):
    fake_tool(tmp_path, "gst", "sleep 0.3; exit 1")
    fake_tool(tmp_path, "bridge", "sleep 30 & wait")
    proc = start(tmp_path, wolf)
    try:
        assert wait_for(lambda: len([p for p in wolf.paths() if p == "sessions/add"]) >= 2)
    finally:
        stop(proc)
    adds = [p for p in wolf.paths() if p == "sessions/add"]
    stops = [b["session_id"] for p, b in wolf.calls if p == "sessions/stop"]
    assert "1001" in stops and "" not in stops
    # Without TV_CLIENT_ID no client session is touched and a dummy client is used.
    assert "500" not in stops and "600" not in stops
    assert all("client_id" not in b for p, b in wolf.calls if p == "sessions/add")
    assert len(adds) >= 2


def test_leftover_session_from_state_file_is_stopped(tmp_path, wolf):
    (tmp_path / "direct-session").write_text("600\n")
    fake_tool(tmp_path, "gst", "sleep 30 & wait")
    bridge = fake_tool(tmp_path, "bridge", "sleep 30 & wait")
    proc = start(tmp_path, wolf)
    try:
        assert wait_for(bridge.exists)
    finally:
        stop(proc)
    stops = [b["session_id"] for p, b in wolf.calls if p == "sessions/stop"]
    assert stops[0] == "600"


def test_missing_sockets_end_the_cycle(tmp_path, wolf):
    wolf.open_sockets = False
    gst = fake_tool(tmp_path, "gst", "sleep 30 & wait")
    proc = start(tmp_path, wolf)
    try:
        assert wait_for(lambda: len([p for p in wolf.paths() if p == "sessions/stop"]) >= 1)
    finally:
        stop(proc)
    assert not gst.exists()
    assert "did not open their sockets" in (tmp_path / "out").read_text()


def test_unknown_app_backs_off(tmp_path, wolf):
    fake_tool(tmp_path, "gst", "sleep 30 & wait")
    proc = start(tmp_path, wolf, TV_APP="Nope")
    try:
        assert wait_for(lambda: "found 0" in (tmp_path / "out").read_text())
    finally:
        stop(proc)
    assert "sessions/add" not in wolf.paths()


def test_sink_overrides():
    d = direct.Direct({"TV_KMS_CONNECTOR": "88", "TV_AUDIO_SINK": "fakesink"})
    cmd = d.receiver_cmd("7")
    assert cmd[cmd.index("kmssink") + 3] == "connector-id=88"
    assert cmd[-1] == "fakesink"
    d = direct.Direct({"TV_VIDEO_SINK": "fakesink sync=false"})
    assert "kmssink" not in d.receiver_cmd("7")


def test_connector_found_from_sysfs(tmp_path):
    # kmssink takes the card's first connector even when nothing is plugged
    # in there (on the host: DP-1, no modes), so pick the connected one.
    sysfs, dev = tmp_path / "sys", tmp_path / "dev"
    dev.mkdir()
    (dev / "card1").touch()
    for name, cid, status in [("card0-HDMI-A-1", 40, "connected"), ("card1-DP-1", 77, "disconnected"),
                              ("card1-HDMI-A-2", 94, "connected")]:
        (sysfs / name).mkdir(parents=True)
        (sysfs / name / "connector_id").write_text(f"{cid}\n")
        (sysfs / name / "status").write_text(f"{status}\n")
    d = direct.Direct({"TV_SYSFS_DRM": str(sysfs), "TV_DEV_DRI": str(dev)})
    assert "connector-id=94" in d.video_sink
    # Nothing connected: leave the choice to kmssink.
    (sysfs / "card1-HDMI-A-2" / "status").write_text("disconnected\n")
    assert "connector-id" not in direct.Direct({"TV_SYSFS_DRM": str(sysfs), "TV_DEV_DRI": str(dev)}).video_sink
