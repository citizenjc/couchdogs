"""stack/images/screen/overlay.py: argument checks and the one-at-a-time pid file.

GTK is not installed where the tests run and never imported here: drawing sits
behind overlay.detach / overlay.show, which the tests replace."""
import os
import signal
import subprocess
import sys
import threading
import time

import pytest

from conftest import STACK

# No __pycache__ in images/: test_images reads every file there as text.
sys.dont_write_bytecode = True
sys.path.insert(0, str(STACK / "images/screen"))
import overlay  # noqa: E402


@pytest.fixture
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(overlay, "is_overlay", lambda pid: True)
    return tmp_path


@pytest.fixture
def spawned(monkeypatch):
    calls = []

    def fake_detach(kind, text, seconds):
        calls.append((kind, text, seconds))
        return 4242

    monkeypatch.setattr(overlay, "detach", fake_detach)
    return calls


@pytest.mark.parametrize("argv", [
    [], ["toast"], ["toast", "hi"], ["toast", "", "4"], ["toast", "hi", "0"],
    ["toast", "hi", "-3"], ["toast", "hi", "61"], ["toast", "hi", "abc"],
    ["toast", "hi", "nan"], ["toast", "hi", "inf"], ["toast", "hi", "4", "x"],
    ["prompt", "q"], ["clear", "x"], ["dance", "hi", "4"],
])
def test_bad_arguments_exit_2_without_drawing(argv, run_dir, spawned):
    with pytest.raises(SystemExit) as e:
        overlay.main(argv)
    assert e.value.code == 2
    assert spawned == []
    assert not (run_dir / "couchdogs-overlay.pid").exists()


def test_toast_and_prompt_start_a_detached_window(run_dir, spawned):
    overlay.main(["toast", "Handheld joined", "4"])
    overlay.main(["prompt", "Ask?", "20"])
    assert spawned == [("toast", "Handheld joined", 4.0), ("prompt", "Ask?", 20.0)]


def test_text_is_never_a_shell_string(run_dir, spawned):
    overlay.main(["toast", "$(touch /x); `id` \"'", "60"])
    assert spawned == [("toast", "$(touch /x); `id` \"'", 60.0)]


def test_new_overlay_stops_the_old_and_records_its_pid(run_dir, spawned, monkeypatch):
    killed = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append((pid, sig)))
    pidfile = run_dir / "couchdogs-overlay.pid"
    pidfile.write_text("777\n")
    overlay.main(["toast", "x", "4"])
    assert killed == [(777, signal.SIGTERM)]
    assert pidfile.read_text().strip() == "4242"


def test_clear_stops_and_removes_the_pid_file(run_dir, spawned, monkeypatch):
    killed = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append((pid, sig)))
    pidfile = run_dir / "couchdogs-overlay.pid"
    pidfile.write_text("777")
    overlay.main(["clear"])
    assert killed == [(777, signal.SIGTERM)]
    assert not pidfile.exists()
    assert spawned == []


def test_stale_pid_file_is_ignored(run_dir, spawned):
    # A process that has exited: its pid is gone, kill says no such process.
    p = subprocess.Popen(["true"])
    p.wait()
    pidfile = run_dir / "couchdogs-overlay.pid"
    pidfile.write_text(str(p.pid))
    overlay.main(["toast", "x", "4"])
    assert pidfile.read_text().strip() == "4242"
    overlay.main(["clear"])
    assert not pidfile.exists()


def test_junk_pid_file_is_ignored(run_dir, spawned):
    (run_dir / "couchdogs-overlay.pid").write_text("not a pid")
    overlay.main(["toast", "x", "4"])
    assert (run_dir / "couchdogs-overlay.pid").read_text().strip() == "4242"


def test_a_reused_pid_is_not_killed(run_dir, spawned, monkeypatch):
    # The pid file outlives the overlay; a pid since given to another process
    # must not get SIGTERM from us (we run as root).
    monkeypatch.setattr(overlay, "is_overlay", lambda pid: False)
    killed = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append(pid))
    (run_dir / "couchdogs-overlay.pid").write_text("777")
    overlay.main(["clear"])
    assert killed == []


def test_run_dir_falls_back_when_xdg_is_unset(monkeypatch):
    # docker exec does not see the entrypoint's exported XDG_RUNTIME_DIR.
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    assert overlay.pid_path().as_posix() == "/run/couchdogs/couchdogs-overlay.pid"


STUB_GI = '''
import os, time
from unittest.mock import MagicMock
def require_version(*a): pass
'''
STUB_REPO = '''
import os, time
from unittest.mock import MagicMock
GLib = MagicMock()
GLib.idle_add = lambda f, *a: f(*a)
Gtk = MagicMock()
Gtk.main = lambda: time.sleep(30)
if os.environ.get("STUB_FAIL"):
    def boom(**kw):
        raise RuntimeError("cannot open display")
    Gtk.Window = boom
'''


@pytest.fixture
def stub_cmd(tmp_path):
    """overlay.py as `couchdogs-overlay` beside a stub gi (GTK is not installed)."""
    gi = tmp_path / "stub/gi"
    gi.mkdir(parents=True)
    (gi / "__init__.py").write_text(STUB_GI)
    (gi / "repository.py").write_text(STUB_REPO)
    exe = tmp_path / "couchdogs-overlay"
    exe.write_text((STACK / "images/screen/overlay.py").read_text())
    env = {**os.environ, "PYTHONPATH": str(tmp_path / "stub"), "PYTHONDONTWRITEBYTECODE": "1",
           "XDG_RUNTIME_DIR": str(tmp_path)}
    env.pop("DISPLAY", None)
    return exe, env, tmp_path


def test_returns_promptly_while_the_window_is_still_up(stub_cmd):
    # The runner's docker exec waits for the stdout pipe to close; the child
    # sleeps 30 s, so capture_output returning proves it let go of the pipes.
    exe, env, run = stub_cmd
    t = time.monotonic()
    try:
        p = subprocess.run([sys.executable, str(exe), "toast", "hi", "30"],
                           env=env, capture_output=True, timeout=10)
        elapsed = time.monotonic() - t
        pid = int((run / "couchdogs-overlay.pid").read_text())
        os.kill(pid, 0)  # still alive
    finally:
        pf = run / "couchdogs-overlay.pid"
        if pf.exists():
            os.kill(int(pf.read_text()), signal.SIGKILL)
    assert p.returncode == 0, p.stderr
    assert elapsed < 5


def test_a_window_that_fails_exits_1_and_leaves_no_pid_file(stub_cmd):
    exe, env, run = stub_cmd
    (run / "couchdogs-overlay.pid").write_text("999999\n")
    p = subprocess.run([sys.executable, str(exe), "toast", "hi", "30"],
                       env={**env, "STUB_FAIL": "1"}, capture_output=True, timeout=10)
    assert p.returncode == 1
    assert b"failed to start" in p.stderr
    assert not (run / "couchdogs-overlay.pid").exists()


def test_display_defaults_for_docker_exec(run_dir, spawned, monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("GDK_BACKEND", raising=False)
    overlay.main(["toast", "x", "4"])
    assert os.environ["DISPLAY"] == ":0"
    assert os.environ["GDK_BACKEND"] == "x11"


def test_a_set_display_is_kept(run_dir, spawned, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":7")
    overlay.main(["clear"])
    assert os.environ["DISPLAY"] == ":7"


def test_a_call_waits_for_the_lock(run_dir, spawned, monkeypatch):
    # While another call holds the lock (it is between read-old and write-new),
    # a second one must not start its window.
    import fcntl
    held = os.open(run_dir / "couchdogs-overlay.lock", os.O_CREAT | os.O_RDWR)
    fcntl.flock(held, fcntl.LOCK_EX)
    t = threading.Thread(target=overlay.main, args=(["toast", "b", "4"],))
    t.start()
    time.sleep(0.3)
    assert spawned == []
    fcntl.flock(held, fcntl.LOCK_UN)
    t.join(timeout=5)
    assert spawned == [("toast", "b", 4.0)]
    os.close(held)


def test_the_child_writes_its_stderr_to_a_log_beside_the_pid_file(run_dir):
    # A GTK traceback before the window shows used to go to /dev/null; the
    # host operator reads this file instead (docker exec <screen> cat ...).
    assert overlay.log_path() == run_dir / "couchdogs-overlay.log"
    (run_dir / "couchdogs-overlay.log").write_text("old traceback\n")
    fd = overlay.open_log()
    os.write(fd, b"new\n")
    os.close(fd)
    assert (run_dir / "couchdogs-overlay.log").read_text() == "new\n"  # truncated per call
