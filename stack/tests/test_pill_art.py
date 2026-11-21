"""The status pill's one art source (ADR 0033): stack/images/screen/pill.py.

The server draws the pill itself, from PNGs this module generates, so the few
numbers it repeats in marker.hpp are checked against the module here. The other
checks need Pillow (the regeneration command has it); they skip without it.
"""
import math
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
    for name, key in (("kMarkerArtHeight", "art_height"),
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


def test_the_pill_sits_in_the_shell_s_logo_block():
    # What every drawer does: the art is drawn for 1080p and scaled (ADR 0033).
    assert pill.ART_HEIGHT == 1080
    assert pill.PILL_H == 72
    # The shell's #where block: 8vh tall, centred in the 12vh header (so 2vh
    # from the top), its left padding 32vh / 3 (shell.css). The badge centres
    # in that padding, the words tab is exactly the block, which is one fixed
    # width (68vh) on every page.
    css = (STACK / "shell/web/shell.css").read_text()
    where = css[css.index("#where {"):]
    where = where[:where.index("}")]
    assert "--top-h: 12vh" in css and "height: 8vh" in where
    assert "calc(32vh / 3)" in where
    assert "width: 68vh" in where
    assert pill.LOGO_W == pytest.approx(1080 * 0.68)
    assert pill.LOGO_TOP == pytest.approx(1080 * 0.02)
    assert pill.LOGO_H == pytest.approx(1080 * 0.08)
    assert pill.LOGO_SPACE == pytest.approx(1080 * 0.32 / 3)
    assert pill.BADGE_CX == pytest.approx(pill.LOGO_SPACE / 2)
    assert pill.BADGE_CY == pytest.approx(pill.LOGO_TOP + pill.LOGO_H / 2)
    left, top, _right, bottom, _r1, _r2 = pill.badge_box()
    assert left >= 0 and top >= pill.LOGO_TOP and bottom <= pill.LOGO_TOP + pill.LOGO_H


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
    assert last.height == round(pill.LOGO_TOP + pill.LOGO_H) and last.width > badge.width
    assert last.width == math.ceil(pill.LOGO_W)
    # Frames grow: the drawer can pick one by time and see the ring become the
    # words with the meter filling.
    widths = [image.open(BRAND / f"leave-{i:02d}.png").width for i in range(pill.PROGRESS_STEPS)]
    assert widths == sorted(widths)


def test_fit_keeps_words_inside_the_block():
    measure = lambda words, size: len(words) * size * 0.5
    assert pill.fit("Hi", 40, measure) == ("Hi", 40)
    words, size = pill.fit("x" * 32, 40, measure)       # 640 at 40: smaller
    assert words == "x" * 32 and size < 40 and measure(words, size) <= pill.WORDS_W
    words, size = pill.fit("x" * 80, 40, measure)       # too long even at least
    assert size == pill.MIN_TEXT_PX and words.endswith("…")
    assert measure(words, size) <= pill.WORDS_W


@pytest.mark.parametrize("words", ["On the TV", "On a handheld with a very long name indeed"])
def test_every_words_art_is_exactly_the_logo_block(words):
    pytest.importorskip("PIL.Image")
    art = pill.render_words(words)
    assert art.size == (math.ceil(pill.LOGO_W), round(pill.LOGO_TOP + pill.LOGO_H))

