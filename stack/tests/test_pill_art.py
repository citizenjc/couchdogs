"""The status pill's one art source (ADR 0033): stack/images/screen/pill.py.

The server draws the pill itself, from PNGs this module generates, so the few
numbers it repeats in marker.hpp are checked against the module here. The other
checks need Pillow (the regeneration command has it); they skip without it.
"""
import re
import sys

import pytest

from conftest import STACK

# No __pycache__ in images/: test_images reads every file there as text.
sys.dont_write_bytecode = True
sys.path.insert(0, str(STACK / "images/screen"))
import pill  # noqa: E402

BRAND = STACK / "server" / "brand"
MARKER_HPP = STACK / "server" / "src" / "marker.hpp"


def test_the_server_header_repeats_the_art_s_module_numbers():
    header = MARKER_HPP.read_text()
    values = pill.layout()
    for name, key in (("kMarkerArtHeight", "art_height"), ("kMarkerMargin", "margin"),
                      ("kMarkerTop", "join_top"),
                      ("kLeaveFrames", "progress_steps"),
                      ("kMarkerFadeSteps", "fade_steps")):
        found = re.search(rf"{name}\s*=\s*(\d+)", header)
        assert found, name
        assert int(found.group(1)) == values[key], name
    fade = re.search(r"kMarkerFade\{(\d+)\}", header)
    assert fade and int(fade.group(1)) == values["fade_ms"]


def test_every_state_has_the_words_or_the_glyph_it_shows():
    # One pill, four states: the words are the module's, so a drawer cannot
    # invent its own.
    assert pill.TV_WORDS == "On the TV"
    assert pill.JOINED_WORDS == "On another screen"
    assert pill.LEAVE_WORDS == "Leave"
    assert pill.HOME_WORDS == "Home"
    assert pill.BADGE_GLYPH == "ring"
    assert set(pill.GLYPH_SHAPES) >= {"screen", "handheld", "ring"}


def test_the_baked_art_is_the_states_the_server_draws():
    assert (BRAND / "on-tv-pill.png").is_file()
    assert (BRAND / "on-screen-pill.png").is_file()
    assert (BRAND / "join-badge.png").is_file()
    frames = sorted(BRAND.glob("leave-*.png"))
    assert len(frames) == pill.PROGRESS_STEPS
    assert frames[0].name == "leave-00.png"
    assert frames[-1].name == f"leave-{pill.PROGRESS_STEPS - 1:02d}.png"
    # The old two-state marker art is gone, not kept beside the new one.
    assert not (BRAND / "on-tv-glyph.png").exists()


def test_the_margin_and_pill_height_scale_with_the_screen():
    # What every drawer does: the art is drawn for 1080p and scaled (ADR 0033).
    assert pill.ART_HEIGHT == 1080
    assert pill.MARGIN == 12
    assert pill.PILL_H == 72
    # 720p: two thirds, the same share of the picture.
    assert round(pill.PILL_H * 720 / pill.ART_HEIGHT) == 48
    assert round(pill.MARGIN * 720 / pill.ART_HEIGHT) == 8
    # A join's pill is one row lower, clear of the joined screen's own notices.
    assert pill.JOIN_TOP == pill.MARGIN + pill.PILL_H + pill.MARGIN == 96
    assert round(pill.JOIN_TOP * 720 / pill.ART_HEIGHT) == 64


def test_the_progress_frames_are_drawn_from_the_badge_to_the_full_pill():
    image = pytest.importorskip("PIL.Image")
    badge = image.open(BRAND / "join-badge.png").convert("RGBA")
    first = image.open(BRAND / "leave-00.png").convert("RGBA")
    last = image.open(BRAND / "leave-29.png").convert("RGBA")
    # Frame 0 is exactly the badge the stream already shows: the ring has
    # nothing to jump to.
    assert first.size == badge.size
    assert first.tobytes() == badge.tobytes()
    # The last frame is the words pill, wider than the badge.
    assert last.height == pill.PILL_H and last.width > badge.width
    # Frames grow: the drawer can pick one by time and see the ring become the
    # words with the meter filling.
    widths = [image.open(BRAND / f"leave-{i:02d}.png").width for i in range(pill.PROGRESS_STEPS)]
    assert widths == sorted(widths)
