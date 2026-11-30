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
    ["prompt", "q"], ["prompt", "Ask?", "20"], ["badge"], ["badge", "nope"], ["progress", "Home"],
    ["progress", "", "1"], ["progress", "Home", "11"], ["clear", "x"], ["cancel", "x"],
    ["daemon", "x"], ["level", "Volume", "0.5"], ["level", "Volume", "1.5", "2"],
    ["level", "", "0.5", "2"], ["level", "Volume", "x", "2"],
    ["listen", "Listening…", "0"], ["listen", "Listening…", "61"],
    ["listen", "", "12"], ["listen", "x" * 41, "12"],
    ["pick", "abc2", "1"], ["pick", "", "0", "1"], ["pick", "abc2", "4", "1"],
    ["pick", "abc2", "-1", "1"], ["pick", "abc2", "x", "1"], ["pick", "abcdefghijklm", "0", "1"],
])
def test_bad_arguments_exit_2_without_sending(argv, run_dir):
    with pytest.raises(SystemExit) as e:
        overlay.cli_message(argv)
    assert e.value.code == 2


def test_the_commands_make_the_daemon_s_messages():
    assert overlay.cli_message(["toast", "Handheld joined", "4"]) == {
        "op": "toast", "text": "Handheld joined", "seconds": 4.0}
    assert overlay.cli_message(["badge", "ring"]) == {"op": "badge", "glyph": "ring"}
    assert overlay.cli_message(["progress", "Home", "1"]) == {
        "op": "progress", "label": "Home", "seconds": 1.0}
    assert overlay.cli_message(["level", "Volume", "0.4", "2"]) == {
        "op": "level", "label": "Volume", "value": 0.4, "seconds": 2.0}
    assert overlay.cli_message(["listen", "Listening…", "12"]) == {
        "op": "listen", "label": "Listening…", "seconds": 12.0}
    assert overlay.cli_message(["pick", "abc2", "1", "1"]) == {
        "op": "pick", "letters": "abc2", "index": 1, "seconds": 1.0}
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


def test_a_level_stays_put_while_its_key_repeats():
    # Each volume press sends a level: a pill that slid in again per press
    # would flicker while a key is held.
    now = 20.0
    first = overlay.apply(overlay.NONE, overlay.message("level", label="Volume", value=0.5, seconds=2), now)
    again = overlay.apply(first, overlay.message("level", label="Volume", value=0.55, seconds=2), now + 1)
    assert again.started == now and again.value == 0.55 and again.until == now + 3
    assert overlay.alpha(again, now + 1.9) == 1.0
    later = overlay.apply(again, overlay.message("level", label="Muted", value=0, seconds=2), now + 9)
    assert later.started == now + 9  # the last one had gone: slide in again
    toast = overlay.apply(overlay.NONE, overlay.message("toast", text="Hi", seconds=4), now)
    assert overlay.apply(toast, overlay.message("level", label="Volume", value=0.5, seconds=2),
                         now + 1).started == now + 1


def test_listen_message():
    assert overlay.message("listen", label="Listening…", seconds=12) == {
        "op": "listen", "label": "Listening…", "seconds": 12.0}
    with pytest.raises(ValueError):
        overlay.message("listen", label="", seconds=12)
    with pytest.raises(ValueError):
        overlay.message("listen", label="x" * 41, seconds=12)
    with pytest.raises(ValueError):
        overlay.message("listen", label="x", seconds=61)


def test_listen_relabel_keeps_its_place():
    # Listening -> Writing is one take: the pill stays put and only its words
    # change, as a held volume key's does.
    n1 = overlay.apply(overlay.NONE, overlay.message("listen", label="Listening…", seconds=12), 0)
    n2 = overlay.apply(n1, overlay.message("listen", label="Writing…", seconds=12), 2)
    assert n2.kind == "listen" and n2.label == "Writing…" and n2.started == 0
    assert n2.until == 14
    later = overlay.apply(n2, overlay.message("listen", label="Listening…", seconds=12), 99)
    assert later.started == 99


def test_a_listen_glyph_breathes_while_it_shows():
    now = 5.0
    notice = overlay.apply(overlay.NONE, overlay.message("listen", label="Listening…", seconds=12), now)
    lowest = min(overlay.breathe(notice, now + i * overlay.BREATHE_PERIOD / 40) for i in range(40))
    highest = max(overlay.breathe(notice, now + i * overlay.BREATHE_PERIOD / 40) for i in range(40))
    assert lowest == pytest.approx(0.5, abs=0.01)
    assert highest == pytest.approx(1.0, abs=0.01)
    # It keeps asking for frames while it shows: a still pill would freeze.
    assert overlay.next_frame(notice, now + 2) == overlay.FRAME_MS / 1000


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
Gdk = MagicMock()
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


def test_a_device_screen_s_daemon_clears_a_stale_frame(tmp_path, monkeypatch, run_dir):
    # A frame left by a daemon that died would stay in the device's stream for
    # good: the headless daemon removes it at start (and at exit).
    stub = tmp_path / "stub"
    (stub / "gi").mkdir(parents=True)
    (stub / "gi/__init__.py").write_text(STUB_GI)
    (stub / "gi/repository.py").write_text(STUB_REPO)
    monkeypatch.syspath_prepend(str(stub))
    monkeypatch.setenv("SCREEN_BACKEND", "headless")
    (run_dir / overlay.FRAME_NAME).write_bytes(b"old")
    sock = overlay.bind(run_dir / overlay.SOCKET_NAME)
    try:
        assert overlay.run(sock) == 0
    finally:
        sock.close()
    assert not (run_dir / overlay.FRAME_NAME).exists()


def test_only_a_device_screen_writes_frames(monkeypatch):
    monkeypatch.delenv("SCREEN_BACKEND", raising=False)
    assert not overlay.headless()
    monkeypatch.setenv("SCREEN_BACKEND", "drm")
    assert not overlay.headless()
    monkeypatch.setenv("SCREEN_BACKEND", "headless")
    assert overlay.headless()


def test_a_frame_round_trips_through_its_layout():
    pixels = bytes(range(256)) * 2  # 2 rows of 256 bytes: 60 px wide, stride 256
    data = overlay.encode_frame(1920, 1080, 12, 14, 60, 2, 256, pixels + b"extra")
    assert data[:8] == b"CDNOTE02"
    assert len(data) == overlay.FRAME_HEADER.size + 512 + overlay.FRAME_COUNT.size
    frame = overlay.decode_frame(data)
    assert frame == {"root": (1920, 1080), "at": (12, 14), "size": (60, 2),
                     "stride": 256, "pixels": pixels, "items": []}


def test_a_v1_frame_still_reads_without_items():
    # An older overlay wrote CDNOTE01 and no trailer: the server keeps reading
    # those files, so decode accepts both magics.
    pixels = bytes(range(256)) * 2
    data = overlay.FRAME_HEADER.pack(b"CDNOTE01", 1920, 1080, 12, 14, 60, 2, 256, 0) + pixels
    frame = overlay.decode_frame(data)
    assert frame["pixels"] == pixels and frame["items"] == []


def test_the_frame_header_is_the_one_the_server_reads():
    # 40 bytes, little endian: stack/server/src/notice_frame.hpp has the same.
    assert overlay.FRAME_HEADER.size == 40
    header = (STACK / "server/src/notice_frame.hpp").read_text()
    assert '"CDNOTE01"' in header and "kNoticeHeaderSize = 40" in header
    assert overlay.FRAME_NAME in header


@pytest.mark.parametrize("args", [
    (0, 1080, 0, 0, 1, 1, 4, b"\0" * 4),        # no root
    (1920, 1080, 0, 0, 0, 1, 4, b"\0" * 4),     # empty pill
    (1920, 1080, 0, 0, 9000, 1, 36000, b""),     # absurd size
    (1920, 1080, 0, 0, 2, 1, 4, b"\0" * 8),     # stride shorter than a row
    (1920, 1080, 0, 0, 1, 2, 4, b"\0" * 4),     # pixels missing
])
def test_a_bad_frame_is_refused(args):
    with pytest.raises(ValueError):
        overlay.encode_frame(*args)


def test_publish_replaces_and_unpublish_removes(run_dir):
    overlay.publish(b"one")
    overlay.publish(b"two")
    assert overlay.frame_path().read_bytes() == b"two"
    assert not (run_dir / (overlay.FRAME_NAME + ".tmp")).exists()
    overlay.unpublish()
    overlay.unpublish()  # nothing there: fine
    assert not overlay.frame_path().exists()


def test_the_pill_module_is_the_one_art_source():
    # The overlay's cairo drawing takes every size and colour from pill.py; the
    # numbers the server repeats are checked against it by test_pill_art.
    assert pill.PILL_H == 48 and pill.LOGO_H == overlay.pill.LOGO_H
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
    width, x_advance, height, y_bearing = 120.0, 122.0, 30.0, -24.0


class _Cairo:
    """Records nothing, answers what draw_pill asks: enough to run every
    state's drawing without pycairo."""
    def text_extents(self, _text):
        return _Extents()

    def __getattr__(self, _name):
        return lambda *a, **k: None


@pytest.mark.parametrize("msg", [
    overlay.message("toast", text="Hi", seconds=4),
    overlay.message("badge", glyph="ring"),
    overlay.message("progress", label="Home", seconds=1),
    overlay.message("level", label="Volume", value=0.3, seconds=2),
    overlay.message("listen", label="Listening…", seconds=12),
    overlay.message("pick", letters=" 0", index=0, seconds=1),
    overlay.message("menu", seconds=6,
                    items=[{"id": "leave", "text": "Leave"},
                           {"id": "close", "text": "Close YouTube"}]),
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
    overlay.message("level", label="Volume", value=0.3, seconds=2),
    overlay.message("listen", label="Listening…", seconds=12),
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
    top = overlay.pill.LOGO_TOP
    assert top <= ink_top and ink_bottom <= top + overlay.pill.LOGO_H


class _Colours(_Recorder):
    """Keeps the colour each piece of text was drawn in."""
    def __init__(self):
        super().__init__()
        self.colour = None

    def set_source_rgba(self, *rgba):
        self.colour = rgba

    def show_text(self, text):
        self.words.append((text, self.at, self.colour))


def test_a_pick_marks_the_letter_a_pause_would_type():
    # ADR 0038 part 4: a remote's 2 tapped twice shows a b c 2 with b marked.
    notice = overlay.apply(overlay.NONE, overlay.message("pick", letters="abc2", index=1, seconds=1), 1.0)
    cr = _Colours()
    overlay.draw_pill(cr, 1920, 1080, notice, 1.5, 1.0)
    letters = [(text, colour) for text, _at, colour in cr.words if text != " "]
    assert [text for text, _ in letters] == ["a", "b", "c", "2"]
    marked = [text for text, colour in letters if colour == overlay._rgba(overlay.pill.ORANGE)]
    assert marked == ["b"]
    # One baseline for the row: the first letter's move_to, nothing after it.
    assert len({at for _text, at, _colour in cr.words}) == 1


def test_a_pick_shows_a_space_as_a_box():
    assert overlay.pick_chars(" 0") == ["\u2423", "0"]


def test_a_pick_stays_put_while_the_key_is_tapped():
    now = 5.0
    first = overlay.apply(overlay.NONE, overlay.message("pick", letters="abc2", index=0, seconds=1), now)
    again = overlay.apply(first, overlay.message("pick", letters="abc2", index=1, seconds=1), now + 0.4)
    assert again.started == now and again.index == 1 and again.until == now + 1.4
    later = overlay.apply(again, overlay.message("pick", letters="def3", index=0, seconds=1), now + 9)
    assert later.started == now + 9


def test_a_question_is_not_a_notice():
    # A question with answers is the shell's centred card, never a pill over
    # the logo (owner, 2026-11-21; ADR 0027 removed the only prompt).
    with pytest.raises(ValueError):
        overlay.message("prompt", text="Stop it?", seconds=4)
    with pytest.raises(ValueError):
        overlay.parse(b'{"op": "prompt", "text": "Stop it?", "seconds": 4}')


# --- The join ring's menu ---------------------------------------------------

def test_menu_message_valid():
    assert overlay.message(
        "menu", seconds=6, items=[{"id": "leave", "text": "Leave"}])["items"] == [
            {"id": "leave", "text": "Leave"}]


def test_a_menu_datagram_keeps_its_items():
    data = overlay.encode({"op": "menu", "seconds": 6,
                           "items": [{"id": "leave", "text": "Leave"}]})
    assert overlay.parse(data)["items"] == [{"id": "leave", "text": "Leave"}]


def test_the_touch_menu_takes_back_home_then_close():
    # ADR 0049: Back goes first; on its own screen the menu is Back, Home, Close.
    items = [{"id": "back", "text": "Back"},
             {"id": "home", "text": "Home"},
             {"id": "close", "text": "Close YouTube"}]
    assert overlay.message("menu", seconds=6, items=items)["items"] == items


@pytest.mark.parametrize("items,seconds", [
    ([], 6),                                             # nothing to tap
    ([{"id": "leave", "text": "Leave"}] * 5, 6),         # more than the frame allows
    ([{"id": "stop", "text": "Stop"}], 6),               # not a menu id
    ([{"id": "leave", "text": ""}], 6),                  # no words
    ([{"id": "leave", "text": "x" * 41}], 6),            # too long for a chip
    ([{"id": "leave", "text": "Leave"}], 0),             # a menu has to end
])
def test_menu_message_rejects(items, seconds):
    with pytest.raises(ValueError):
        overlay.message("menu", seconds=seconds, items=items)


MENU_ITEMS = [{"id": "leave", "text": "Leave"},
              {"id": "close", "text": "Close YouTube"}]


def _menu(now=0.0):
    return overlay.apply(overlay.NONE, overlay.message("menu", seconds=6, items=MENU_ITEMS), now)


def test_menu_boxes_inside_block():
    # The chips are hit areas the server sees only through the frame file, so
    # they must stay inside the block and start where the words do.
    pill = overlay.pill
    notice = _menu()
    scale = 1080 / pill.ART_HEIGHT
    boxes = overlay.menu_boxes(notice, 1920, 1080)
    left, top, right, bottom = (v * scale for v in pill.tab_box()[:4])
    assert [b[0] for b in boxes] == ["leave", "close"]
    for _id, x, y, w, h in boxes:
        assert x >= pill.TEXT_X * scale
        assert left <= x and x + w <= right
        assert top <= y and y + h <= bottom
    (_, ax, _, aw, _), (_, bx, _, _bw, _) = boxes
    assert ax + aw <= bx  # the chips do not overlap


def test_menu_boxes_scale():
    notice = _menu()
    small = overlay.menu_boxes(notice, 1920, 1080)
    big = overlay.menu_boxes(notice, 3840, 2160)
    for (sid, sx, sy, sw, sh), (bid, bx, by, bw, bh) in zip(small, big):
        assert sid == bid
        for got, want in ((bx, 2 * sx), (by, 2 * sy), (bw, 2 * sw), (bh, 2 * sh)):
            assert abs(got - want) <= 1


def test_draw_menu_chips_are_the_hit_boxes(monkeypatch):
    # The frame writes menu_boxes and the server taps those; the drawer must
    # use the same rectangles, or a tap lands on a chip's edge or past it.
    notice = _menu()
    rects = []
    real_rounded = overlay.rounded

    def record(cr, x, y, w, h, r):
        rects.append((x, y, w, h))
        real_rounded(cr, x, y, w, h, r)

    monkeypatch.setattr(overlay, "rounded", record)
    overlay.draw_menu(_Cairo(), notice, 1.0, 0, 1920, 1080)
    assert rects == [(x, y, w, h) for _id, x, y, w, h in overlay.menu_boxes(notice, 1920, 1080)]


def test_frame_v2_roundtrip():
    pixels = bytes(64)
    data = overlay.encode_frame(1920, 1080, 0, 0, 4, 1, 16, pixels,
                                items=[("leave", 10, 20, 30, 40)])
    assert data[:8] == b"CDNOTE02"
    assert overlay.decode_frame(data)["items"] == [("leave", 10, 20, 30, 40)]


class _Image:
    """The few pixels frame_bytes asks an image for; render() needs cairo."""
    def get_width(self):
        return 4

    def get_height(self):
        return 1

    def get_stride(self):
        return 16

    def get_data(self):
        return bytes(16)


def test_frame_bytes_menu_has_items(monkeypatch):
    # The server hit-tests the boxes in the file, so the drawer writes the same
    # ids and a toast writes none. render() is cairo's; a stub image keeps this
    # test of the frame's item trailer runnable where pycairo is not installed.
    monkeypatch.setattr(overlay, "render", lambda notice, now, w, h: (0, 0, _Image()))
    now = 1.0
    notice = _menu(now)
    shown = now + overlay.FADE_IN
    frame = overlay.decode_frame(overlay.frame_bytes(notice, shown, 1920, 1080))
    assert [item[0] for item in frame["items"]] == [
        item[0] for item in overlay.menu_boxes(notice, 1920, 1080)]
    toast = overlay.apply(overlay.NONE, overlay.message("toast", text="Hi", seconds=4), now)
    assert overlay.decode_frame(overlay.frame_bytes(toast, shown, 1920, 1080))["items"] == []


def test_menu_clear():
    now = 3.0
    notice = _menu(now)
    assert overlay.apply(notice, overlay.parse(overlay.encode({"op": "clear"})),
                         now + 1) == overlay.NONE


class _Boxes(_Cairo):
    """Keeps every path's arcs, so a test can see the pill's outline."""
    def __init__(self, advance):
        self.advance, self.xs, self.ys, self.sizes = advance, [], [], []

    def set_font_size(self, size):
        self.size = size

    def text_extents(self, text):
        e = _Extents()
        e.x_advance = e.width = self.advance(text, self.size)
        return e

    def show_text(self, _text):
        self.sizes.append(self.size)

    def arc(self, x, y, r, _a, _b):
        self.xs += [x - r, x + r]
        self.ys += [y - r, y + r]


@pytest.mark.parametrize("text", ["Hi", "Hold Guide, Back or Esc for Home", "W" * 80])
def test_every_words_notice_is_exactly_the_logo_block(text):
    # Owner, 2026-11-21: "some are bigger than the logo or have different
    # shapes". Short or long words, the pill is the block: never wider, never
    # taller; long words get smaller instead.
    pill = overlay.pill
    cr = _Boxes(lambda words, size: len(words) * size * 0.6)
    notice = overlay.apply(overlay.NONE, overlay.message("toast", text=text, seconds=4), 1.0)
    overlay.draw_pill(cr, 1920, 1080, notice, 1.5, 1.0)
    assert max(cr.xs) == pytest.approx(pill.LOGO_W)
    assert min(cr.ys) == pytest.approx(pill.LOGO_TOP)
    assert max(cr.ys) == pytest.approx(pill.LOGO_TOP + pill.LOGO_H)
    assert pill.MIN_TEXT_PX <= cr.sizes[-1] <= pill.TEXT_PX

