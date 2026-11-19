"""stack/images/screen/overlay.py: the status pill's daemon (ADR 0033).

The notice state machine, the validation and the socket are pure and tested
here; the GTK drawing is imported only inside run(), so nothing here needs a
display. One test runs run() with a stub gi to check the daemon comes up and
goes down without GTK.
"""
import json
import os
import socket
import sys
import time
from pathlib import Path

import pytest

from conftest import STACK

# No __pycache__ in images/: test_images reads every file there as text.
sys.dont_write_bytecode = True
sys.path.insert(0, str(STACK / "images/screen"))
import overlay  # noqa: E402
import pill  # noqa: E402


@pytest.fixture
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def bound(run_dir):
    sock = overlay.bind(run_dir / overlay.SOCKET_NAME)
    yield sock
    sock.close()


# --- What the command line accepts ------------------------------------------

@pytest.mark.parametrize("argv", [
    [], ["dance"], ["toast"], ["toast", "hi"], ["toast", "", "4"], ["toast", "hi", "0"],
    ["toast", "hi", "-3"], ["toast", "hi", "61"], ["toast", "hi", "abc"],
    ["toast", "hi", "nan"], ["toast", "hi", "inf"], ["toast", "hi", "4", "x"],
    ["prompt", "q"], ["badge"], ["badge", "nope"], ["progress", "Home"],
    ["progress", "", "1"], ["progress", "Home", "11"], ["clear", "x"], ["cancel", "x"],
    ["daemon", "x"],
])
def test_bad_arguments_exit_2_without_sending(argv, run_dir):
    with pytest.raises(SystemExit) as e:
        overlay.cli_message(argv)
    assert e.value.code == 2


def test_the_commands_make_the_daemon_s_messages():
    assert overlay.cli_message(["toast", "Handheld joined", "4"]) == {
        "op": "toast", "text": "Handheld joined", "seconds": 4.0}
    assert overlay.cli_message(["prompt", "Ask?", "20"])["keys"] == [["A", "Yes"], ["B", "No"]]
    assert overlay.cli_message(["badge", "ring"]) == {"op": "badge", "glyph": "ring"}
    assert overlay.cli_message(["progress", "Home", "1"]) == {
        "op": "progress", "label": "Home", "seconds": 1.0}
    assert overlay.cli_message(["cancel"]) == {"op": "cancel"}
    assert overlay.cli_message(["clear"]) == {"op": "clear"}
    assert overlay.cli_message(["daemon"]) == {"op": "daemon"}


def test_a_parsed_datagram_keeps_its_text_as_data():
    assert overlay.parse(b'{"op":"toast","text":"$(touch /x); `id` \\"\'","seconds":60}') == {
        "op": "toast", "text": "$(touch /x); `id` \"'", "seconds": 60.0}


@pytest.mark.parametrize("data", [
    b"not json", b"[]", b'{"op":"dance"}', b'{"op":"toast"}',
    b'{"op":"toast","text":"hi","seconds":true}', b'{"op":"progress","label":"Home","seconds":-1}',
])
def test_a_datagram_that_is_not_a_notice_is_refused(data):
    with pytest.raises((ValueError, KeyError, TypeError)):
        overlay.parse(data)


# --- The notice state machine -----------------------------------------------

def test_a_toast_fades_in_and_out_and_is_over():
    now = 100.0
    notice = overlay.apply(overlay.NONE, overlay.message("toast", text="Hi", seconds=4), now)
    assert notice.kind == "toast"
    assert overlay.alpha(notice, now) == 0.0          # the first frame
    assert overlay.alpha(notice, now + overlay.FADE_IN) == 1.0
    assert overlay.alpha(notice, now + 2) == 1.0
    assert 0 < overlay.alpha(notice, now + 3.95) < 1  # fading out before its end
    assert overlay.alpha(notice, now + 4) == 0.0
    assert not overlay.visible(notice, now + 4.3)
    assert overlay.settled(notice, now + 4.3)          # nothing left to animate
    assert not overlay.settled(notice, now + 2)        # still up: keep ticking


def test_a_badge_stays_until_it_is_cleared():
    now = 10.0
    badge = overlay.apply(overlay.NONE, overlay.message("badge", glyph="ring"), now)
    assert badge.kind == "badge" and badge.until is None
    assert overlay.visible(badge, now + 3600)
    assert overlay.alpha(badge, now + 1) == 1.0
    assert overlay.settled(badge, now + 1)             # shown once, no ticking
    assert overlay.apply(badge, overlay.message("clear"), now + 2) == overlay.NONE


def test_progress_fills_from_one_message_and_cancel_takes_it_away():
    now = 50.0
    notice = overlay.apply(overlay.NONE, overlay.message("progress", label="Home", seconds=1.0), now)
    assert overlay.progress(notice, now) == 0.0
    assert overlay.progress(notice, now + 0.5) == pytest.approx(0.5)
    assert overlay.progress(notice, now + 1) == 1.0
    assert overlay.progress(notice, now + 9) == 1.0
    assert overlay.alpha(notice, now + 0.5) == 1.0     # a meter does not fade while it fills
    assert overlay.settled(notice, now + 1)            # full: the drawer can stop
    assert overlay.apply(notice, overlay.message("cancel"), now + 0.4).kind == "none"


def test_the_pill_slides_in_and_out():
    now = 5.0
    notice = overlay.apply(overlay.NONE, overlay.message("toast", text="Hi", seconds=4), now)
    assert overlay.slide(notice, now) == -overlay.SLIDE
    assert overlay.slide(notice, now + overlay.FADE_IN) == 0
    assert overlay.slide(notice, now + 3.95) < 0        # leaving again


def test_the_daemon_s_socket_takes_one_datagram(bound, run_dir):
    assert overlay.send(overlay.message("toast", text="Hi", seconds=4))
    data = bound.recv(4096)
    assert json.loads(data) == {"op": "toast", "text": "Hi", "seconds": 4.0}
    # A socket path with no daemon on it is not an error: the notice is lost.
    assert not overlay.send({"op": "clear"}, run_dir / "nobody.sock")


def test_the_socket_is_open_to_the_runner_container(run_dir):
    # The runner is another container (uid 1000) and sends the datagrams.
    path = run_dir / overlay.SOCKET_NAME
    sock = overlay.bind(path)
    try:
        assert (path.stat().st_mode & 0o777) == 0o777
    finally:
        sock.close()


def test_a_stale_socket_file_does_not_block_the_daemon(run_dir):
    path = run_dir / overlay.SOCKET_NAME
    path.write_text("")
    sock = overlay.bind(path)
    sock.close()


def test_the_socket_path_is_in_the_screen_s_run_dir(monkeypatch):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    assert overlay.socket_path().as_posix() == "/run/couchdogs/couchdogs-overlay.sock"


STUB_GI = '''
import time
from unittest.mock import MagicMock
def require_version(*a): pass
'''
STUB_REPO = '''
import time
from unittest.mock import MagicMock
# Only names real PyGObject has: a plain MagicMock let GLib.unix_fd_add (the C
# name, missing in Python) pass here and kill the daemon on the TV.
GLib = MagicMock(spec=["io_add_watch", "IOChannel", "IO_IN", "PRIORITY_DEFAULT",
                       "timeout_add", "source_remove", "unix_signal_add"])
GLib.io_add_watch = lambda *a: 0
GLib.timeout_add = lambda *a: 0
GLib.unix_signal_add = lambda *a: 0
Gtk = MagicMock()
Gtk.main = lambda: None
'''


def test_the_daemon_comes_up_and_goes_down_without_a_display(tmp_path, monkeypatch, run_dir):
    # run() is the only place GTK is imported: a stub proves the daemon's own
    # startup (the socket, the window creation, the main loop) is display-free
    # until the window itself is drawn.
    stub = tmp_path / "stub"
    (stub / "gi").mkdir(parents=True)
    (stub / "gi/__init__.py").write_text(STUB_GI)
    (stub / "gi/repository.py").write_text(STUB_REPO)
    monkeypatch.syspath_prepend(str(stub))
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("GDK_BACKEND", raising=False)
    sock = overlay.bind(run_dir / overlay.SOCKET_NAME)
    try:
        assert overlay.run(sock) == 0
    finally:
        try:
            sock.close()
        except OSError:
            pass
    # The `docker exec` fallback still sets the screen's own display.
    assert os.environ["DISPLAY"] == ":0" and os.environ["GDK_BACKEND"] == "x11"


def test_the_pill_module_is_the_one_art_source():
    # The overlay's cairo drawing takes every size and colour from pill.py; the
    # numbers the server repeats are checked against it by test_pill_art.
    assert pill.PILL_H == 72 and pill.MARGIN == overlay.pill.MARGIN
    assert pill.glyph_shapes("ring")[0][0] == "ring"


def test_a_badge_keeps_ticking_until_its_fade_in_is_over():
    # The first tick comes FRAME_MS after the datagram: a badge that called
    # itself settled then would stay drawn at a fifth of its opacity for ever.
    now = 10.0
    badge = overlay.apply(overlay.NONE, overlay.message("badge", glyph="ring"), now)
    assert overlay.next_frame(badge, now + overlay.FRAME_MS / 1000) == overlay.FRAME_MS / 1000
    assert not overlay.settled(badge, now + overlay.FRAME_MS / 1000)
    assert overlay.next_frame(badge, now + overlay.FADE_IN) is None


def test_a_still_toast_waits_for_its_fade_out_instead_of_redrawing():
    # Gamescope redraws, and every stream encodes, each frame the overlay
    # draws: a toast standing still asks for no frames until it starts to go.
    now = 100.0
    notice = overlay.apply(overlay.NONE, overlay.message("toast", text="Hi", seconds=4), now)
    frame = overlay.FRAME_MS / 1000
    assert overlay.next_frame(notice, now + 0.05) == frame             # fading in
    assert overlay.next_frame(notice, now + 1) == pytest.approx(4 - overlay.FADE_OUT - 1)
    assert overlay.next_frame(notice, now + 3.9) == frame              # fading out
    assert overlay.next_frame(notice, now + 4.3) is None               # gone
    progress = overlay.apply(overlay.NONE, overlay.message("progress", label="Home", seconds=1), now)
    assert overlay.next_frame(progress, now + 0.5) == frame            # the meter fills


class _Extents:
    width, height, y_bearing = 120.0, 30.0, -24.0


class _Cairo:
    """Records nothing, answers what draw_pill asks: enough to run every
    state's drawing without pycairo."""
    def text_extents(self, _text):
        return _Extents()

    def __getattr__(self, _name):
        return lambda *a, **k: None


@pytest.mark.parametrize("msg", [
    overlay.message("toast", text="Hi", seconds=4),
    overlay.message("prompt", text="Stop it?", seconds=4, keys=(("A", "Yes"), ("B", "No"))),
    overlay.message("badge", glyph="ring"),
    overlay.message("progress", label="Home", seconds=1),
])
def test_every_state_draws(msg):
    notice = overlay.apply(overlay.NONE, msg, 1.0)
    overlay.draw_pill(_Cairo(), 1920, 1080, notice, 1.5, 1.0)


class _Recorder(_Cairo):
    """Keeps where each show_text drew its words."""
    def __init__(self):
        self.at, self.words = None, []

    def move_to(self, x, y):
        self.at = (x, y)

    def show_text(self, text):
        self.words.append((text, self.at))


@pytest.mark.parametrize("msg", [
    overlay.message("toast", text="Hi", seconds=4),
    overlay.message("progress", label="Home", seconds=1),
])
def test_the_words_sit_inside_the_pill(msg):
    # Seen on the TV: every notice's words a line above its pill (the
    # baseline took cairo's negative bearing the wrong way round).
    notice = overlay.apply(overlay.NONE, msg, 1.0)
    cr = _Recorder()
    overlay.draw_pill(cr, 1920, 1080, notice, 1.5, 1.0)
    (_text, (_x, baseline)), = cr.words
    ink_top = baseline + _Extents.y_bearing
    ink_bottom = ink_top + _Extents.height
    top = overlay.pill.MARGIN
    assert top <= ink_top and ink_bottom <= top + overlay.pill.PILL_H
