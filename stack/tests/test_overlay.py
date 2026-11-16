"""stack/images/screen/overlay.py: argument checks and the one-at-a-time pid file.

GTK is not installed where the tests run and never imported here: drawing sits
behind overlay.detach / overlay.show, which the tests replace."""
import os
import signal
import subprocess
import sys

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
