import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from conftest import STACK

SUPERVISOR = STACK / "tv/supervisor.py"
TOKEN = "t" * 32


def fake_moonlight(tmp_path: Path, stream_body: str) -> Path:
    """A moonlight stand-in that logs its calls; `stream` runs stream_body."""
    calls = tmp_path / "calls"
    fake = tmp_path / "moonlight"
    fake.write_text(
        "#!/bin/bash\n"
        f'echo "$*" >> {calls}\n'
        'if [ "$1" = stream ]; then\n'
        f"trap 'echo term >> {calls}; exit 0' TERM\n"
        f"{stream_body}\n"
        "fi\n"
    )
    fake.chmod(0o755)
    return calls


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Run:
    def __init__(self, tmp_path: Path, **env: str):
        self.out = tmp_path / "out"
        self.calls = tmp_path / "calls"
        full = {
            "PATH": os.environ["PATH"],
            "MOONLIGHT": str(tmp_path / "moonlight"),
            "SLEEP": "0", "WOLF_WAIT": "0", "END_GRACE": "0.5",
            "SHORT_STREAM": "0", "RETRY_MIN": "0.1", "RETRY_MAX": "0.2",
            **env,
        }
        self.f = self.out.open("w")
        self.proc = subprocess.Popen(
            [sys.executable, str(SUPERVISOR)], env=full, stdout=self.f, stderr=subprocess.STDOUT
        )

    def lines(self) -> list[str]:
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def wait_for(self, cond, timeout: float = 8) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if cond(self.lines()):
                return
            time.sleep(0.05)
        raise AssertionError(f"timed out; calls={self.lines()} out={self.out.read_text()}")

    def stop(self) -> int:
        self.proc.send_signal(signal.SIGTERM)
        code = self.proc.wait(timeout=15)
        self.f.close()
        return code

    def log(self) -> str:
        return self.out.read_text()


@pytest.fixture
def runs():
    started: list[Run] = []
    yield started
    for r in started:
        if r.proc.poll() is None:
            r.proc.kill()
            r.proc.wait()


def start(runs, tmp_path, **env) -> Run:
    r = Run(tmp_path, **env)
    runs.append(r)
    return r


def streams(lines: list[str]) -> int:
    return sum(1 for l in lines if l.startswith("stream "))


def test_quit_then_stream_again_after_clean_end(runs, tmp_path: Path):
    fake_moonlight(tmp_path, "exit 0")
    r = start(runs, tmp_path)
    r.wait_for(lambda l: streams(l) >= 2)
    assert r.stop() == 0
    lines = r.lines()
    assert lines[:4] == [
        "quit 127.0.0.1",
        "stream 127.0.0.1 Wolf UI --resolution 1920x1080 --fps 60 --performance-overlay",
        "quit 127.0.0.1",
        "stream 127.0.0.1 Wolf UI --resolution 1920x1080 --fps 60 --performance-overlay",
    ]


def test_settings_passed_to_stream(runs, tmp_path: Path):
    fake_moonlight(tmp_path, "exec sleep 30")
    r = start(runs, tmp_path, TV_APP="EmulationStation", TV_RESOLUTION="3840x2160", TV_FPS="30")
    r.wait_for(lambda l: streams(l) == 1)
    r.stop()
    assert "stream 127.0.0.1 EmulationStation --resolution 3840x2160 --fps 30 --performance-overlay" in r.lines()


def test_quit_failure_tolerated(runs, tmp_path: Path):
    calls = tmp_path / "calls"
    fake = tmp_path / "moonlight"
    fake.write_text(f'#!/bin/bash\necho "$*" >> {calls}\n[ "$1" = quit ] && exit 3\nexec sleep 30\n')
    fake.chmod(0o755)
    r = start(runs, tmp_path)
    r.wait_for(lambda l: streams(l) == 1)
    r.stop()
    assert "quit: no session" in r.log()


def test_closes_error_dialog(runs, tmp_path: Path):
    # Moonlight after a failed stream: logs the error, then waits on a dialog.
    fake_moonlight(tmp_path, 'echo "00:40:18 - Qt Critical: Connection terminated"\nwhile :; do sleep 0.1; done')
    r = start(runs, tmp_path)
    r.wait_for(lambda l: streams(l) >= 2)
    r.stop()
    assert r.lines()[2] == "term"
    assert "still open" in r.log()
    assert "Qt Critical: Connection terminated" in r.log()  # Moonlight's output is passed on


def test_decoder_reset_mid_stream_not_treated_as_end(runs, tmp_path: Path):
    # Moonlight prints its video stats whenever it rebuilds the decoder, also
    # in the middle of a healthy stream.
    fake_moonlight(tmp_path, 'echo "Global video stats"\nwhile :; do sleep 0.1; done')
    r = start(runs, tmp_path)
    r.wait_for(lambda l: streams(l) == 1)
    time.sleep(1.5)  # three times END_GRACE
    assert "term" not in r.lines() and streams(r.lines()) == 1
    r.stop()


def test_backs_off_on_quick_failures(runs, tmp_path: Path):
    fake_moonlight(tmp_path, "exit 1")
    r = start(runs, tmp_path, SHORT_STREAM="10")
    r.wait_for(lambda l: streams(l) >= 4)
    r.stop()
    waits = [l.split("retry in ")[1] for l in r.log().splitlines() if "retry in " in l]
    assert waits[:3] == ["0.1s", "0.2s", "0.2s"]


def test_sigterm_stops_without_new_stream(runs, tmp_path: Path):
    fake_moonlight(tmp_path, "while :; do sleep 0.1; done")
    r = start(runs, tmp_path)
    r.wait_for(lambda l: streams(l) == 1)
    assert r.stop() == 0
    lines = r.lines()
    # Moonlight is stopped, then the Wolf session is ended (not left for the next start).
    assert lines[-2:] == ["term", "quit 127.0.0.1"]
    assert streams(lines) == 1


def request(port: int, method: str, path: str, token: str | None = None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, None


def wait_listening(port: int, timeout: float = 5) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise AssertionError("control port not listening")


def test_control_restart_needs_token(runs, tmp_path: Path):
    fake_moonlight(tmp_path, "while :; do sleep 0.1; done")
    port = free_port()
    r = start(runs, tmp_path, TV_CONTROL_TOKEN=TOKEN, TV_CONTROL_PORT=str(port), TV_CONTROL_BIND="127.0.0.1")
    wait_listening(port)
    r.wait_for(lambda l: streams(l) == 1)
    assert request(port, "GET", "/status")[0] == 401
    assert request(port, "POST", "/restart", "wrong" * 8)[0] == 401
    status, body = request(port, "GET", "/status", TOKEN)
    assert status == 200 and body["state"] == "streaming"
    assert request(port, "POST", "/restart", TOKEN)[0] == 202
    r.wait_for(lambda l: streams(l) == 2)
    r.stop()
    assert r.lines()[:4] == ["quit 127.0.0.1", r.lines()[1], "term", "quit 127.0.0.1"]
    assert r.lines()[1].startswith("stream ")
    assert TOKEN not in r.log()


def test_restart_requests_never_skip_teardown_wait(runs, tmp_path: Path):
    # Wolf needs SLEEP seconds after a quit before a new stream; a second
    # button press must not cut that short.
    calls = tmp_path / "calls"
    fake = tmp_path / "moonlight"
    fake.write_text(
        "#!/bin/bash\n"
        f'echo "$(date +%s.%N) $1" >> {calls}\n'
        '[ "$1" = stream ] || exit 0\n'
        "trap 'exit 0' TERM\n"
        "while :; do sleep 0.1; done\n"
    )
    fake.chmod(0o755)
    port = free_port()
    r = start(runs, tmp_path, SLEEP="1", TV_CONTROL_TOKEN=TOKEN, TV_CONTROL_PORT=str(port),
              TV_CONTROL_BIND="127.0.0.1")
    wait_listening(port)
    r.wait_for(lambda l: sum(x.endswith(" stream") for x in l) == 1)
    for _ in range(3):
        assert request(port, "POST", "/restart", TOKEN)[0] == 202
        time.sleep(0.2)
    r.wait_for(lambda l: sum(x.endswith(" stream") for x in l) == 2)
    time.sleep(1.5)
    r.stop()
    events = [(float(x.split()[0]), x.split()[1]) for x in r.lines()]
    last_quit = None
    for t, what in events:
        if what == "quit":
            last_quit = t
        elif what == "stream":
            assert last_quit is not None and t - last_quit >= 1.0, events


def test_control_off_without_token(runs, tmp_path: Path):
    fake_moonlight(tmp_path, "while :; do sleep 0.1; done")
    r = start(runs, tmp_path)
    r.wait_for(lambda l: streams(l) == 1)
    r.stop()
    assert "control: off" in r.log()


def test_control_refuses_short_token(runs, tmp_path: Path):
    fake_moonlight(tmp_path, "while :; do sleep 0.1; done")
    port = free_port()
    r = start(runs, tmp_path, TV_CONTROL_TOKEN="short", TV_CONTROL_PORT=str(port))
    r.wait_for(lambda l: streams(l) == 1)
    r.stop()
    assert "too short" in r.log()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=0.2)


def test_stop_waits_for_a_slow_quit(runs, tmp_path: Path):
    # `moonlight quit` takes over 3 s on the real host; the quit on stop must
    # finish, and all of it inside compose's 15 s stop grace.
    calls = tmp_path / "calls"
    fake = tmp_path / "moonlight"
    fake.write_text(
        "#!/bin/bash\n"
        f'echo "$*" >> {calls}\n'
        '[ "$1" = quit ] && { sleep 3.5; echo "quit done" >> ' f"{calls}" '; exit 0; }\n'
        "trap 'exit 0' TERM\n"
        "while :; do sleep 0.1; done\n"
    )
    fake.chmod(0o755)
    r = start(runs, tmp_path)
    r.wait_for(lambda l: streams(l) == 1)
    s = time.monotonic()
    assert r.stop() == 0
    assert time.monotonic() - s < 15
    assert r.lines()[-1] == "quit done"
    assert r.log().splitlines()[-2:] == ["quit: old session ended", "supervisor: stopped"]
