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
                      ("kMarkerFadeSteps", "fade_steps"),
                      ("kMarkerDimOpacity", "dim_opacity")):
        found = re.search(rf"{name}\s*=\s*(\d+)", header)
        assert found, name
        assert int(found.group(1)) == values[key], name
    fade = re.search(r"kMarkerFade\{(\d+)\}", header)
    assert fade and int(fade.group(1)) == values["fade_ms"]
    # The ring's wait before it dims is the stream's ``words`` setting's
    # neighbour: three seconds of words, ten before the ring rests dimmed.
    dim = re.search(r"kMarkerDimAfter\{(\d+)\}", header)
    assert dim and int(dim.group(1)) == values["dim_after_ms"]
    assert values["dim_after_ms"] == pill.DIM_AFTER_MS
    assert values["dim_opacity"] == round(255 * pill.DIM_SHARE)
    words = re.search(r"kMarkerWords\{(\d+)\}", header)
    assert words and int(words.group(1)) == 3000


def test_every_state_has_the_words_or_the_glyph_it_shows():
    # One pill, four states: the words are the module's, so a drawer cannot
    # invent its own.
    assert pill.TV_WORDS == "On the TV"
    assert pill.JOINED_WORDS == "On another screen"
    assert pill.LEAVE_WORDS == "Leave"
    assert pill.HOME_WORDS == "Home"
    assert pill.BADGE_GLYPH == "ring"
    assert pill.MENU_GLYPH == "menu"
    assert pill.MENU_WORDS == "Menu"
    assert set(pill.GLYPH_SHAPES) >= {"screen", "handheld", "ring", "mic", "menu"}


def test_mic_glyph_fits_the_box():
    assert all(0 <= v <= 64 for s in pill.glyph_shapes("mic") for v in s[1:5])


def test_every_glyph_is_centred_in_its_64_unit_box():
    # The owner saw the icon and the words of a hint out of line (2026-11-21):
    # the "screen" glyph sat at 10..44, so its centre was 27 and the icon drew
    # 5 px above the words' centre at 1080p. Every glyph's shapes stay centred
    # on 32, across as well as down, so a drawer can place them by their box.
    for name, shapes in pill.GLYPH_SHAPES.items():
        tops, bottoms, lefts, rights = [], [], [], []
        for shape in shapes:
            if shape[0] == "rect":
                _, x0, y0, x1, y1, _radius, _color = shape
                lefts.append(x0)
                rights.append(x1)
                tops.append(y0)
                bottoms.append(y1)
            else:  # a ring: an annulus round (cx, cy)
                _, cx, cy, radius, _width, _color = shape
                lefts.append(cx - radius)
                rights.append(cx + radius)
                tops.append(cy - radius)
                bottoms.append(cy + radius)
        assert (min(tops) + max(bottoms)) / 2 == pytest.approx(32, abs=1), name
        assert (min(lefts) + max(rights)) / 2 == pytest.approx(32, abs=1), name


def test_the_baked_art_is_the_states_the_server_draws():
    assert (BRAND / "on-tv-pill.png").is_file()
    assert (BRAND / "on-screen-pill.png").is_file()
    assert (BRAND / "join-badge.png").is_file()
    # The touch-only menu's words and badge (ADR 0048), baked like the ring.
    assert (BRAND / "menu-pill.png").is_file()
    assert (BRAND / "menu-badge.png").is_file()
    frames = sorted(BRAND.glob("leave-*.png"))
    assert len(frames) == pill.PROGRESS_STEPS
    assert frames[0].name == "leave-00.png"
    assert frames[-1].name == f"leave-{pill.PROGRESS_STEPS - 1:02d}.png"
    # The old two-state marker art is gone, not kept beside the new one.
    assert not (BRAND / "on-tv-glyph.png").exists()


def test_the_pill_sits_in_the_shell_s_logo_block():
    # What every drawer does: the art is drawn for 1080p and scaled (ADR 0033).
    assert pill.ART_HEIGHT == 1080
    # The ring is a small pill now (owner, 2026-11-21: 48, was 72), centred in
    # the block's space like the words' glyph.
    assert pill.PILL_H == 48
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
    # The block's right end is the app tiles' and cards' radius (1.5vh), not a
    # circle: the owner asked for one radius across the shell (2026-11-21).
    assert "border-radius: 0 1.5vh 1.5vh 0" in where
    tile = css[css.index(".tile {"):]
    assert "border-radius: 1.5vh" in tile[:tile.index("}")]
    assert pill.LOGO_R == pytest.approx(1080 * 0.015)
    assert pill.LOGO_W == pytest.approx(1080 * 0.68)
    assert pill.LOGO_TOP == pytest.approx(1080 * 0.02)
    assert pill.LOGO_H == pytest.approx(1080 * 0.08)
    assert pill.LOGO_SPACE == pytest.approx(1080 * 0.32 / 3)
    assert pill.BADGE_CX == pytest.approx(pill.LOGO_SPACE / 2)
    assert pill.BADGE_CY == pytest.approx(pill.LOGO_TOP + pill.LOGO_H / 2)
    left, top, _right, bottom, r1, r2 = pill.tab_box()
    assert top == pill.LOGO_TOP and bottom == pill.LOGO_TOP + pill.LOGO_H
    # Square where it touches the screen's edge, the shell's radius at the
    # round end (shell.css #where, .tile, .wrow, #card .item).
    assert (r1, r2) == (0.0, pill.LOGO_R)
    left, top, _right, bottom, r1, r2 = pill.badge_box()
    assert left >= 0 and top >= pill.LOGO_TOP and bottom <= pill.LOGO_TOP + pill.LOGO_H
    assert r1 == r2 == pill.PILL_H / 2  # the badge stays a circle
    # The glyph shrinks with the badge, so the ring keeps its share of the
    # circle, and grows back to a words pill's as a hold grows the pill.
    assert pill.BADGE_GLYPH_PX == pytest.approx(pill.GLYPH * 48 / 72, abs=1)
    assert pill.glyph_px(pill.badge_box()) == pill.BADGE_GLYPH_PX
    assert pill.glyph_px(pill.tab_box()) == pill.GLYPH
    assert pill.BADGE_GLYPH_PX < pill.glyph_px(pill.progress_shape(0.2)[0]) < pill.GLYPH


def test_the_meter_s_rest_is_opaque_at_any_fade():
    # Owner, 2026-11-21: the unfilled bar was fully transparent, so it looked
    # odd over the logo. Solid at full, and blended toward BG as a solid while
    # the meter fades in, never drawn with a lower alpha.
    assert pill.TRACK[3] == 255
    assert pill.TRACK != pill.BG
    assert pill.track_color(1.0) == pill.TRACK
    assert pill.track_color(0.0) == pill.BG
    for fade in (0.0, 0.25, 0.5, 1.0):
        assert pill.track_color(fade)[3] == 255
    # Opaque art: the track over the block never lets the logo through. t=0.6
    # has the words and meter fully in and the fill still short of the end.
    image = pytest.importorskip("PIL.Image")
    art = pill.render_progress(0.6)
    x = round(pill.LOGO_W - pill.PAD_RIGHT - 6)
    y = round(pill.LOGO_TOP + pill.LOGO_H - pill.PAD_BOTTOM - pill.TRACK_H / 2)
    assert art.getpixel((x, y)) == pill.TRACK
    # Mid fade (t=0.4: fade 0.25) the track is a solid blend, not see-through.
    _box, fade, _fill = pill.progress_shape(0.4)
    assert 0 < fade < 1
    assert pill.render_progress(0.4).getpixel((x, y)) == pill.track_color(fade)


def test_the_ring_rests_dimmed_after_its_wait():
    # The owner, 2026-11-21: a join's ring is a quieter indicator than a notice.
    # The numbers every drawer fades it by are the art module's: a share of full
    # opacity, reached over the crossfade's steps after a wait (marker.hpp,
    # view.py), with both drawers taking them from `layout`.
    assert pill.DIM_AFTER_MS == 10000
    assert 0.3 <= pill.DIM_SHARE <= 0.5
    assert pill.layout()["dim_opacity"] == round(255 * pill.DIM_SHARE)
    assert pill.PROGRESS_STEPS == 30  # a smaller badge, but the same hold frames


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

