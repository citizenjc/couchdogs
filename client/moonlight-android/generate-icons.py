"""Renders the Couchdogs Android icons from the brand/ SVGs.

Writes into assets/ at moonlight-android's own res paths, so apply.sh can
copy them over the cloned upstream tree and the Couchdogs mark replaces
Moonlight's in place. Three renderings:

- the legacy launcher icon (all densities): brand/couchdogs-icon.svg, the
  rounded warm-white tile the launcher uses on Android < 8;
- the adaptive icon foreground (all densities): brand/couchdogs-mark.svg on
  transparency, sized inside the 108dp canvas's safe zone (the background
  layer's colour is patched in values/ic_launcher_background.xml);
- the TV banner: brand/couchdogs-mark-dark.svg, the mark lit by its blue
  glow on navy, which brand/ generated for dark TV home screens;
- the PC grid badge: brand/couchdogs-icon.svg again, small, for the corner
  of a Couchdogs host's tile in the host list.

    uv run --no-project --with cairosvg python client/moonlight-android/generate-icons.py
"""
import os
import re

import cairosvg

HERE = os.path.dirname(os.path.abspath(__file__))
BRAND = os.path.join(HERE, "..", "..", "brand")
RES = os.path.join(HERE, "assets", "app", "src", "main", "res")

BG = "#FAF7F2"    # warm white (brand palette): the icon background
NAVY = "#13203D"  # brand dark navy: the TV banner background


def inner(name):
    # the drawing content of a brand SVG, to re-embed in a new viewBox
    text = open(os.path.join(BRAND, name)).read().strip()
    return re.sub(r"^<svg[^>]*>", "", text).replace("</svg>", "")


def svg2png(svg, path, width, height):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        cairosvg.svg2png(bytestring=svg.encode(), write_to=fh,
                         output_width=width, output_height=height)


# Legacy launcher icons: couchdogs-icon.svg is already a square rounded tile,
# rendered at each density's full-bleed size.
LEGACY = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}
# Adaptive icon foregrounds: 108dp per density, mark on transparency inside
# the ~66dp safe zone.
FOREGROUND = {"mdpi": 108, "hdpi": 162, "xhdpi": 216, "xxhdpi": 324,
              "xxxhdpi": 432}

icon = open(os.path.join(BRAND, "couchdogs-icon.svg")).read()
mark = inner("couchdogs-mark.svg")

# The mark is 200x140; at 45/108 of the canvas its width is 64dp, so the
# whole drawing sits inside the safe zone and survives launchers' masks.
scale = 45.0 / 140.0
tx = (108 - 200 * scale) / 2
ty = (108 - 45) / 2
foreground = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 108 108">'
    f'<g transform="translate({tx:.2f} {ty:.2f}) scale({scale:.4f})">{mark}</g>'
    "</svg>"
)

for density, size in LEGACY.items():
    path = os.path.join(RES, f"mipmap-{density}", "ic_launcher.png")
    svg2png(icon, path, size, size)
    print("written", path)

for density, size in FOREGROUND.items():
    path = os.path.join(RES, f"mipmap-{density}", "ic_launcher_foreground.png")
    svg2png(foreground, path, size, size)
    print("written", path)

# The TV banner (320x180, leanback's requirement): mark-dark's content box is
# 260x196 (viewBox -30 -28 260 196), scaled to 83% and centred on navy.
s = 0.83
cx = (320 - 260 * s) / 2 + 30 * s
cy = (180 - 196 * s) / 2 + 28 * s
banner = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 180">'
    f'<rect width="320" height="180" fill="{NAVY}"/>'
    f'<g transform="translate({cx:.2f} {cy:.2f}) scale({s})">'
    + inner("couchdogs-mark-dark.svg") + "</g></svg>"
)
path = os.path.join(RES, "drawable-xhdpi", "atv_banner.png")
svg2png(banner, path, 320, 180)
print("written", path)

# The badge in the corner of a Couchdogs host's tile in the host list: the
# legacy launcher tile again, 64px at xhdpi means 32dp on screen.
path = os.path.join(RES, "drawable-xhdpi", "couchdogs_badge.png")
svg2png(icon, path, 64, 64)
print("written", path)
