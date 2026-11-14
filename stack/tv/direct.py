"""Direct mode (ADR 0008): the TV shows Wolf's frames without encoding.

One cycle: add a Wolf session of our own through the API, start it with
pipelines that hand raw frames and audio to two unix sockets, ping it (Wolf
starts pipelines on a ping), then run a GStreamer receiver that draws on HDMI
and plays on ALSA, plus the pad bridge. The cycle ends when either of them
exits or the supervisor asks; the session is always stopped afterwards.
"""
import os
import secrets
import shlex
import socket
import subprocess
import threading
import time
from pathlib import Path

import wolfapi

LOCAL = "127.0.0.1"


def log(msg: str) -> None:
    print(f"direct: {msg}", flush=True)


def connected_connector(sysfs: Path, dev: Path) -> str:
    """Id of the first connected connector on a card passed into the container.

    kmssink otherwise takes the card's first connector even when nothing is
    plugged in there, finds no modes and fails ("Could not get allowed GstCaps").
    """
    for c in sorted(sysfs.glob("card*-*")):
        card = c.name.split("-", 1)[0]
        try:
            if (dev / card).exists() and (c / "status").read_text().strip() == "connected":
                return (c / "connector_id").read_text().strip()
        except OSError:
            continue
    return ""


class Direct:
    def __init__(self, env: dict):
        self.sock = env.get("WOLF_SOCKET", "/run/wolf/wolf.sock")
        # The same volume is /run/user/wolf (Wolf's runtime dir) inside Wolf.
        self.run_here = Path(env.get("WOLF_RUN_DIR", "/run/wolf"))
        self.run_in_wolf = env.get("WOLF_RUN_DIR_IN_WOLF", "/run/user/wolf")
        self.app = env.get("TV_APP", "Wolf UI")
        self.client_id = env.get("TV_CLIENT_ID", "")
        w, _, h = env.get("TV_RESOLUTION", "1920x1080").partition("x")
        self.width, self.height, self.fps = int(w), int(h), int(env.get("TV_FPS", "60"))
        self.state_file = Path(env.get("TV_DIRECT_STATE", "/data/direct-session"))
        self.gst = env.get("GST_LAUNCH", "gst-launch-1.0")
        self.bridge = shlex.split(env.get("PADBRIDGE", "/padbridge.py"))
        connector = env.get("TV_KMS_CONNECTOR") or connected_connector(
            Path(env.get("TV_SYSFS_DRM", "/sys/class/drm")), Path(env.get("TV_DEV_DRI", "/dev/dri")))
        self.video_sink = env.get("TV_VIDEO_SINK") or (
            "kmssink force-modesetting=true sync=false" + (f" connector-id={connector}" if connector else ""))
        self.audio_sink = env.get("TV_AUDIO_SINK") or "alsasink device=default sync=false"
        # Wolf matches a 4-byte ping by client IP and source port = session port.
        self.ping_ports = (int(env.get("TV_VIDEO_PORT", "40100")), int(env.get("TV_AUDIO_PORT", "40200")))
        self.wolf_ping_ports = (int(env.get("WOLF_VIDEO_PING_PORT", "48100")),
                                int(env.get("WOLF_AUDIO_PING_PORT", "48200")))
        self.socket_wait = float(env.get("SOCKET_WAIT", "10"))

    def api(self, path: str, body: dict | None = None) -> dict:
        return wolfapi.call(self.sock, path, body)

    def ready(self) -> bool:
        try:
            self.api("apps")
            return True
        except wolfapi.WolfError:
            return False

    def cleanup(self) -> None:
        """Stop our leftover session, and the TV client's (e.g. Moonlight's)."""
        old = self.state_file.read_text().strip() if self.state_file.exists() else ""
        try:
            sessions = self.api("sessions")["sessions"]
        except wolfapi.WolfError as e:
            log(f"cleanup skipped: {e}")
            return
        # Wolf lists sessions without a session_id field: a session's id is
        # its client_id (the paired client's id, or a random one for ours).
        for s in sessions:
            sid = str(s.get("client_id", ""))
            if sid and sid in (old, self.client_id):
                self.stop_session(sid)
        self.state_file.unlink(missing_ok=True)

    def stop_session(self, sid: str) -> None:
        if not sid.isdigit():
            # Wolf's API crashes the whole Wolf process on a non-numeric id.
            log(f"not stopping invalid session id {sid!r}")
            return
        try:
            self.api("sessions/stop", {"session_id": sid})
            log(f"session {sid} stopped")
        except wolfapi.WolfError as e:
            log(f"stop {sid}: {e}")

    def add_session(self) -> str:
        apps = [a for a in self.api("apps")["apps"] if a.get("title") == self.app]
        if len(apps) != 1:
            raise wolfapi.WolfError(f"expected one app titled {self.app!r} in Wolf's Moonlight profile, found {len(apps)}")
        key = secrets.token_hex(16)  # unused: nothing is encrypted on this path
        # Wolf gives an RTSP SETUP to the first session whose rtsp_fake_ip
        # equals the request's address, which is empty in SETUP: an empty
        # one here took over the next real client's stream. Random, as Wolf
        # makes its own.
        fake_ip = ".".join(str(secrets.randbelow(256)) for _ in range(4))
        body = {"client_ip": LOCAL, "aes_key": key, "aes_iv": key, "rtsp_fake_ip": fake_ip,
                "video_width": self.width, "video_height": self.height,
                "video_refresh_rate": self.fps, "audio_channel_count": 2, "app_id": str(apps[0]["id"])}
        if self.client_id:
            # The TV's paired client keeps its app state folder (Wolf UI's
            # data); Wolf resets the client's settings unless they are passed.
            clients = [c for c in self.api("clients")["clients"] if str(c.get("client_id")) == self.client_id]
            if not clients:
                raise wolfapi.WolfError(f"TV_CLIENT_ID {self.client_id} is not a paired client")
            body["client_id"] = self.client_id
            body["client_settings"] = clients[0].get("settings", {})
        sid = str(self.api("sessions/add", body)["session_id"])
        self.state_file.write_text(sid + "\n")
        return sid

    def socket_names(self, sid: str) -> tuple[str, str]:
        return f"couchdogs-tv-{sid}-video.sock", f"couchdogs-tv-{sid}-audio.sock"

    def pipelines(self, sid: str) -> tuple[str, str]:
        v, a = (f"{self.run_in_wolf}/{n}" for n in self.socket_names(sid))
        # unixfdsink only sends memory it allocated, so the last element
        # before it must really convert (a passthrough hands on Wolf's own
        # buffers and the pipeline fails). Video: Wolf's frames are RGBx, so
        # BGRx always converts and costs next to nothing. Audio: pulse's
        # format varies between runs, so go through F64LE, which it never
        # gives, and back.
        video = ("interpipesrc name=interpipesrc_{session_id}_video listen-to={session_id}_video "
                 "is-live=true stream-sync=restart-ts max-bytes=0 max-buffers=1 leaky-type=downstream "
                 f"! videoconvert ! video/x-raw,format=BGRx ! unixfdsink socket-path={v}")
        audio = ("interpipesrc name=interpipesrc_{session_id}_audio listen-to={session_id}_audio "
                 "is-live=true stream-sync=restart-ts max-bytes=0 max-buffers=3 block=false "
                 "! audioconvert ! audio/x-raw,format=F64LE "
                 f"! audioconvert ! audio/x-raw,format=S32LE ! unixfdsink socket-path={a}")
        return video, audio

    def start_session(self, sid: str) -> None:
        video, audio = self.pipelines(sid)
        # Only checked for 16-byte pings (we send 4-byte ones), but random so
        # no other client's ping can ever match it.
        payload = [33 + secrets.randbelow(94) for _ in range(16)]  # printable, like Wolf's
        key = secrets.token_hex(16)
        self.api("sessions/start", {
            "session_id": sid,
            "video_session": {
                "display_mode": {"width": self.width, "height": self.height, "refreshRate": self.fps},
                "gst_pipeline": video, "render_node": "", "session_id": sid, "port": self.ping_ports[0],
                "timeout_ms": 7000, "wait_for_ping": True, "packet_size": 1024,
                "frames_with_invalid_ref_threshold": 0, "fec_percentage": 20, "min_required_fec_packets": 2,
                "bitrate_kbps": 20000, "slices_per_frame": 1, "color_range": "MPEG", "color_space": "BT709",
                "client_ip": LOCAL, "rtp_secret_payload": payload},
            "audio_session": {
                "gst_pipeline": audio, "session_id": sid, "encrypt_audio": False, "aes_key": key, "aes_iv": key,
                "port": self.ping_ports[1], "wait_for_ping": True, "client_ip": LOCAL,
                "rtp_secret_payload": payload, "packet_duration": 5,
                "audio_mode": {"channels": 2, "streams": 1, "coupled_streams": 1,
                               "speakers": ["FRONT_LEFT", "FRONT_RIGHT"], "bitrate": 96000, "sample_rate": 48000}},
        })

    def ping(self) -> None:
        # Wolf starts the session's pipelines (and the app's display) on a
        # ping it can match; one sent right after sessions/start can arrive
        # before Wolf listens for it, so wait_for_sockets repeats it.
        for src, dst in zip(self.ping_ports, self.wolf_ping_ports):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind((LOCAL, src))
                s.sendto(b"PING", (LOCAL, dst))

    def receiver_cmd(self, sid: str) -> list[str]:
        v, a = (str(self.run_here / n) for n in self.socket_names(sid))
        return [self.gst, "-e",
                "unixfdsrc", f"socket-path={v}", "!", "queue", "max-size-buffers=2", "leaky=downstream", "!",
                *shlex.split(self.video_sink),
                "unixfdsrc", f"socket-path={a}", "!", "queue", "!", "audioconvert", "!", "audioresample", "!",
                *shlex.split(self.audio_sink)]

    def wait_for_sockets(self, sid: str, stopped: threading.Event) -> bool:
        paths = [self.run_here / n for n in self.socket_names(sid)]
        end = time.monotonic() + self.socket_wait
        while time.monotonic() < end and not stopped.is_set():
            if all(p.exists() for p in paths):
                return True
            self.ping()
            stopped.wait(0.5)
        return False

    def remove_sockets(self, sid: str) -> None:
        for n in self.socket_names(sid):
            (self.run_here / n).unlink(missing_ok=True)

    def stream(self, stopped: threading.Event, restart: threading.Event) -> bool:
        """One direct cycle; True if a stop or restart request ended it."""
        try:
            sid = self.add_session()
        except wolfapi.WolfError as e:
            log(f"no session: {e}")
            return False
        log(f"session {sid} for {self.app!r} at {self.width}x{self.height}@{self.fps}")
        procs: list[subprocess.Popen] = []
        requested = False
        try:
            self.start_session(sid)
            if not self.wait_for_sockets(sid, stopped):
                log("Wolf's pipelines did not open their sockets")
                return stopped.is_set()
            procs.append(subprocess.Popen(self.receiver_cmd(sid)))
            procs.append(subprocess.Popen([*self.bridge, sid]))
            while all(p.poll() is None for p in procs):
                if stopped.is_set() or restart.is_set():
                    requested = True
                    break
                stopped.wait(0.2)
            for p, name in zip(procs, ("receiver", "padbridge")):
                if p.poll() is not None:
                    log(f"{name} exited ({p.returncode})")
        except (wolfapi.WolfError, OSError) as e:
            log(f"cycle failed: {e}")
        finally:
            for p in procs:
                if p.poll() is None:
                    p.terminate()
            for p in procs:
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
            self.stop_session(sid)
            self.state_file.unlink(missing_ok=True)
            self.remove_sockets(sid)
        return requested
