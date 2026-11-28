"""Couchdogs brand generator: three dogs peeking over a couch, plus the wordmark.

Writes couchdogs-mark.svg (and -mark-dark.svg), couchdogs-icon.svg and couchdogs-logo.svg next to this file
(or into the directory given as the first argument). The wordmark is Quicksand Bold
(fonts/, SIL OFL 1.1) converted to paths, so the SVGs need no installed fonts.

    uv run --no-project --with fonttools python brand/generate.py
"""
import os
import sys

from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

HERE = os.path.dirname(os.path.abspath(__file__))
out = sys.argv[1] if len(sys.argv) > 1 else HERE
FONT = os.path.join(HERE, "fonts", "Quicksand-Bold.ttf")

# palette: navy pack, coral couch, warm white; "dogs" text a shade deeper than the couch
COUCH, DARK, EYE, BG = "#FC7749", "#13203D", "#FAF7F2", "#FAF7F2"
DOGS_TEXT = "#F46A3A"
MUZ = "#4A5372"   # muzzles, tail tip, hound ear fold
EAR = "#2C3759"   # hound ears: a second tone so they read where they overlap the head

def head(cx, cy, r, pointy=False):
    if pointy:
        k = 1.8
        l = f"{cx-r*0.895},{cy-r*0.2} {cx-r*0.68},{cy-r*k} {cx-r*0.05},{cy-r*0.8}"
        rr = f"{cx+r*0.895},{cy-r*0.2} {cx+r*0.68},{cy-r*k} {cx+r*0.05},{cy-r*0.8}"
        ears = (f'<polygon points="{l}" fill="{DARK}" stroke="{DARK}" stroke-width="3" stroke-linejoin="round"/>'
                f'<polygon points="{rr}" fill="{DARK}" stroke="{DARK}" stroke-width="3" stroke-linejoin="round"/>')
        ears_front = ""
    else:
        ears = ""
        ears_front = (f'<ellipse cx="{cx-r*1.08}" cy="{cy+r*0.2}" rx="{r*0.3}" ry="{r*0.78}" transform="rotate(14 {cx-r*1.08} {cy+r*0.2})" fill="{DARK}" stroke="{BG}" stroke-width="2"/>'
                      f'<ellipse cx="{cx+r*1.08}" cy="{cy+r*0.2}" rx="{r*0.3}" ry="{r*0.78}" transform="rotate(-14 {cx+r*1.08} {cy+r*0.2})" fill="{DARK}" stroke="{BG}" stroke-width="2"/>')
    return (ears + f'<ellipse cx="{cx}" cy="{cy}" rx="{r}" ry="{r*1.08}" fill="{DARK}"/>'
            f'<ellipse cx="{cx}" cy="{cy+r*0.5}" rx="{r*0.48}" ry="{r*0.4}" fill="{MUZ}"/>'
            f'<ellipse cx="{cx}" cy="{cy+r*0.28}" rx="{r*0.2}" ry="{r*0.13}" fill="{DARK}"/>'
            f'<circle cx="{cx-r*0.4}" cy="{cy-r*0.22}" r="{max(2,r*0.13)}" fill="{EYE}"/><circle cx="{cx-r*0.4}" cy="{(cy-r*0.22)+(max(2,r*0.13))*0.1}" r="{(max(2,r*0.13))*0.6}" fill="{DARK}"/>'
            f'<circle cx="{cx+r*0.4}" cy="{cy-r*0.22}" r="{max(2,r*0.13)}" fill="{EYE}"/><circle cx="{cx+r*0.4}" cy="{(cy-r*0.22)+(max(2,r*0.13))*0.1}" r="{(max(2,r*0.13))*0.6}" fill="{DARK}"/>' + ears_front)


def pug(cx, cy, r):
    # wide flat face, small folded ears at the top corners, short wide muzzle
    ears = (f'<path d="M{cx-r*0.95},{cy-r*0.55} L{cx-r*1.35},{cy-r*0.15} L{cx-r*0.75},{cy-r*0.05} Z" fill="{DARK}" stroke="{BG}" stroke-width="2" stroke-linejoin="round"/>'
            f'<path d="M{cx+r*0.95},{cy-r*0.55} L{cx+r*1.35},{cy-r*0.15} L{cx+r*0.75},{cy-r*0.05} Z" fill="{DARK}" stroke="{BG}" stroke-width="2" stroke-linejoin="round"/>')
    face = (f'<ellipse cx="{cx}" cy="{cy}" rx="{r*1.15}" ry="{r*0.98}" fill="{DARK}"/>'
            f'<ellipse cx="{cx}" cy="{cy+r*0.45}" rx="{r*0.62}" ry="{r*0.34}" fill="{MUZ}"/>'
            f'<ellipse cx="{cx}" cy="{cy+r*0.3}" rx="{r*0.24}" ry="{r*0.14}" fill="{DARK}"/>'
            f'<path d="M{cx-r*0.3},{cy-r*0.55} q{r*0.3},{-r*0.12} {r*0.6},0" fill="none" stroke="{MUZ}" stroke-width="1.6" stroke-linecap="round"/>'
            f'<circle cx="{cx-r*0.5}" cy="{cy-r*0.15}" r="{r*0.17}" fill="{EYE}"/><circle cx="{cx-r*0.5}" cy="{(cy-r*0.15)+(r*0.17)*0.1}" r="{(r*0.17)*0.6}" fill="{DARK}"/>'
            f'<circle cx="{cx+r*0.5}" cy="{cy-r*0.15}" r="{r*0.17}" fill="{EYE}"/><circle cx="{cx+r*0.5}" cy="{(cy-r*0.15)+(r*0.17)*0.1}" r="{(r*0.17)*0.6}" fill="{DARK}"/>')
    return face + ears

def poodle(cx, cy, r):
    # fluffy topknot and fluffy hanging ears
    puff = lambda x, y, rr: f'<circle cx="{x}" cy="{y}" r="{rr}" fill="{DARK}"/>'
    top = "".join(puff(cx+x*r, cy+y*r, rr*r) for x, y, rr in ((-0.44, -0.92, 0.34), (-0.17, -1.18, 0.37), (0.17, -1.18, 0.37), (0.44, -0.92, 0.34)))
    ears = "".join(puff(cx+s*r*dx, cy+r*dy, r*rr) for s in (-1, 1)
                   for dx, dy, rr in ((0.86, -0.3, 0.34), (1.0, 0.1, 0.38), (1.04, 0.52, 0.38), (0.98, 0.92, 0.35)))
    face = (f'<ellipse cx="{cx}" cy="{cy+r*0.05}" rx="{r*0.8}" ry="{r*1.0}" fill="{DARK}"/>'
            f'<ellipse cx="{cx}" cy="{cy+r*0.55}" rx="{r*0.38}" ry="{r*0.38}" fill="{MUZ}"/>'
            f'<ellipse cx="{cx}" cy="{cy+r*0.36}" rx="{r*0.17}" ry="{r*0.12}" fill="{DARK}"/>'
            f'<circle cx="{cx-r*0.33}" cy="{cy-r*0.15}" r="{max(2,r*0.13)}" fill="{EYE}"/><circle cx="{cx-r*0.33}" cy="{(cy-r*0.15)+(max(2,r*0.13))*0.1}" r="{(max(2,r*0.13))*0.6}" fill="{DARK}"/>'
            f'<circle cx="{cx+r*0.33}" cy="{cy-r*0.15}" r="{max(2,r*0.13)}" fill="{EYE}"/><circle cx="{cx+r*0.33}" cy="{(cy-r*0.15)+(max(2,r*0.13))*0.1}" r="{(max(2,r*0.13))*0.6}" fill="{DARK}"/>')
    P = lambda x, y: f"{cx+x*r:.2f},{cy+y*r:.2f}"
    mouth = f'<path d="M{P(-0.12,0.72)} Q{P(0,0.84)} {P(0.12,0.72)}" fill="none" stroke="{DARK}" stroke-width="0.5" stroke-linecap="round"/>'
    return top + ears + face + mouth


def hound(cx, cy, r):
    P = lambda x, y: f"{cx+x*r:.2f},{cy+y*r:.2f}"
    def ear(s):
        # attached high on the skull, folds over at the top, widens and rounds at the bottom
        d = (f"M{P(s*0.55,-0.85)} C{P(s*1.05,-0.95)} {P(s*1.3,-0.55)} {P(s*1.3,-0.1)} "
             f"C{P(s*1.32,0.45)} {P(s*1.38,0.95)} {P(s*1.08,1.05)} "
             f"C{P(s*0.82,1.12)} {P(s*0.72,0.7)} {P(s*0.78,0.2)} "
             f"C{P(s*0.82,-0.25)} {P(s*0.75,-0.55)} {P(s*0.55,-0.85)} Z")
        fold = f"M{P(s*0.62,-0.78)} C{P(s*1.0,-0.8)} {P(s*1.18,-0.55)} {P(s*1.2,-0.3)}"
        return (f'<path d="{d}" fill="{EAR}"/>'
                f'<path d="{fold}" fill="none" stroke="{MUZ}" stroke-width="1.6" stroke-linecap="round"/>')
    # skull narrower at the top, cheeks wider, soft jowls at the bottom
    skull = (f"M{P(0,-1.02)} C{P(0.5,-1.02)} {P(0.78,-0.7)} {P(0.84,-0.2)} "
             f"C{P(0.9,0.3)} {P(0.95,0.72)} {P(0.62,0.95)} "
             f"C{P(0.38,1.1)} {P(-0.38,1.1)} {P(-0.62,0.95)} "
             f"C{P(-0.95,0.72)} {P(-0.9,0.3)} {P(-0.84,-0.2)} "
             f"C{P(-0.78,-0.7)} {P(-0.5,-1.02)} {P(0,-1.02)} Z")
    # muzzle as two lip lobes, so the bottom is not a single circle
    muzzle = (f'<ellipse cx="{cx-r*0.26}" cy="{cy+r*0.6}" rx="{r*0.34}" ry="{r*0.32}" fill="{MUZ}"/>'
              f'<ellipse cx="{cx+r*0.26}" cy="{cy+r*0.6}" rx="{r*0.34}" ry="{r*0.32}" fill="{MUZ}"/>'
              f'<ellipse cx="{cx}" cy="{cy+r*0.38}" rx="{r*0.32}" ry="{r*0.26}" fill="{MUZ}"/>')
    # neck: tapers from the jowls down into the couch back
    neck = f'<path d="M{P(-0.62,0.4)} C{P(-0.66,0.9)} {P(-0.72,1.2)} {P(-0.8,1.7)} L{P(0.8,1.7)} C{P(0.72,1.2)} {P(0.66,0.9)} {P(0.62,0.4)} Z" fill="{DARK}"/>'
    return (neck + f'<path d="{skull}" fill="{DARK}"/>' + muzzle +
            f'<ellipse cx="{cx}" cy="{cy+r*0.32}" rx="{r*0.21}" ry="{r*0.14}" fill="{DARK}"/>'
            f'<path d="M{P(0,0.45)} L{P(0,0.62)}" stroke="{DARK}" stroke-width="0.5" stroke-linecap="round"/>'
            f'<circle cx="{cx-r*0.4}" cy="{cy-r*0.2}" r="{max(2,r*0.13)}" fill="{EYE}"/><circle cx="{cx-r*0.4}" cy="{(cy-r*0.2)+(max(2,r*0.13))*0.1}" r="{(max(2,r*0.13))*0.6}" fill="{DARK}"/>'
            f'<circle cx="{cx+r*0.4}" cy="{cy-r*0.2}" r="{max(2,r*0.13)}" fill="{EYE}"/><circle cx="{cx+r*0.4}" cy="{(cy-r*0.2)+(max(2,r*0.13))*0.1}" r="{(max(2,r*0.13))*0.6}" fill="{DARK}"/>'
            + ear(-1) + ear(1))

def neck(cx, cy, r, top, bottom):
    # tapers from under the jaw down into the couch back (couch top is y=58)
    P = lambda x, y: f"{cx+x*r:.2f},{y:.2f}"
    y0, y1 = cy + r*0.4, 62
    return (f'<path d="M{P(-top,y0)} C{P(-top*1.05,y0+(y1-y0)*0.5)} {P(-bottom*0.95,y1-3)} {P(-bottom,y1)} '
            f'L{P(bottom,y1)} C{P(bottom*0.95,y1-3)} {P(top*1.05,y0+(y1-y0)*0.5)} {P(top,y0)} Z" fill="{DARK}"/>')

SCALE = 0.92

def sized(cx, svg):
    # shrink a dog around the point where it meets the couch back
    return f'<g transform="translate({cx} 58) scale({SCALE}) translate({-cx} -58)">{svg}</g>'

FLOOR = 130

def seated(cx, w):
    # sitting dog seen from the front under the couch: haunches out at the sides
    # with back paws pointing outward, two front legs with a gap between them
    k = w / 12
    out = []
    for sgn in (-1, 1):
        hx = cx + sgn*9*k
        out.append(f'<ellipse cx="{hx}" cy="{FLOOR-7}" rx="{7.5*k}" ry="9" fill="{DARK}"/>')
        out.append(f'<ellipse cx="{cx+sgn*14.5*k}" cy="{FLOOR-2.3}" rx="{4.4*k}" ry="2.3" fill="{DARK}"/>')
    for sgn in (-1, 1):
        lx = cx + sgn*4.2*k
        out.append(f'<rect x="{lx-2.9*k}" y="116" width="{5.8*k}" height="{FLOOR-116-2}" fill="{DARK}" stroke="{BG}" stroke-width="1.2"/>')
        out.append(f'<ellipse cx="{lx}" cy="{FLOOR-2.4}" rx="{3.8*k}" ry="2.6" fill="{DARK}" stroke="{BG}" stroke-width="1.2"/>')
        out.append(f'<rect x="{lx-2.3*k}" y="{FLOOR-5.5}" width="{4.6*k}" height="3.5" fill="{DARK}"/>')
    return "".join(out)

def taper(p0, p1, p2, p3, w0, w1, fill, n=24):
    # filled shape along a cubic curve, w0 wide at the base narrowing to w1 at the tip
    import math
    def pt(t):
        u = 1 - t
        return tuple(u**3*a + 3*u*u*t*b + 3*u*t*t*c + t**3*d for a, b, c, d in zip(p0, p1, p2, p3))
    pts = [pt(i / n) for i in range(n + 1)]
    left, right = [], []
    for i, (x, y) in enumerate(pts):
        x0, y0 = pts[max(i - 1, 0)]; x1, y1 = pts[min(i + 1, n)]
        dx, dy = x1 - x0, y1 - y0; L = math.hypot(dx, dy) or 1
        nx, ny = -dy / L, dx / L
        w = (w0 + (w1 - w0) * i / n) / 2
        left.append(f"{x+nx*w:.2f},{y+ny*w:.2f}"); right.append(f"{x-nx*w:.2f},{y-ny*w:.2f}")
    tip = pts[-1]
    return (f'<polygon points="{" ".join(left + right[::-1])}" fill="{fill}"/>'
            f'<circle cx="{tip[0]:.2f}" cy="{tip[1]:.2f}" r="{w1/2:.2f}" fill="{fill}"/>')

def tails():
    # up behind the dog, wagging out over the couch back, curling at the tip
    def split(p0, p1, p2, p3, t):
        lerp = lambda a, b: (a[0] + (b[0]-a[0])*t, a[1] + (b[1]-a[1])*t)
        a, b, c = lerp(p0, p1), lerp(p1, p2), lerp(p2, p3)
        d, e = lerp(a, b), lerp(b, c); f = lerp(d, e)
        return (p0, a, d, f), (f, e, c, p3)
    base, tip = split((46, 72), (30, 68), (12, 60), (16, 42), 0.8)
    wsplit = 7 + (3.6 - 7) * 0.8
    # tapered tail; the last fifth is the lighter tip
    hound_tail = taper(*base, 7, wsplit, DARK) + taper(*tip, wsplit, 3.6, MUZ)
    poodle_tail = (taper((154, 72), (168, 68), (184, 60), (180, 46), 4.2, 2.2, DARK)
                   + f'<circle cx="180" cy="42.5" r="4.6" fill="{DARK}"/><circle cx="176.6" cy="45" r="3" fill="{DARK}"/><circle cx="183.4" cy="45" r="3" fill="{DARK}"/>')
    return hound_tail + poodle_tail

# Wolf traced from a reference drawing. Left half of the silhouette in reference-image
# pixels (centre x=958), from the forehead centre down past the couch line.
# Each item: end point, optional cubic control points (None = straight line).
WOLF_LEFT = [
    ((958,195), None),
    ((890,205), ((930,195),(905,198))),
    ((785,75),  ((860,165),(810,110))),   # inner ear edge up to the tip
    ((748,72),  ((772,48),(756,50))),     # rounded tip
    ((712,350), ((715,140),(700,260))),   # outer ear edge
    ((658,470), ((690,385),(668,425))),   # cheek
    ((640,526), None), ((676,505), None), # ruff tuft, pointing down and out
    ((662,575), ((668,535),(662,555))),
    ((656,636), None), ((692,602), None), # second tuft
    ((685,685), ((688,635),(685,660))),   # third tuft: same spacing as the first two,
    ((687,748), None), ((717,712), None), # pointing straight down, closer to the body
    ((716,1000), ((712,780),(715,880))),  # neck, a bit slimmer than the face
]

def wolf(cx, top=5.0, s=0.0633):
    T = lambda p: f"{cx+(p[0]-958)*s:.2f},{top+(p[1]-50)*s:.2f}"
    X = lambda x: cx+(x-958)*s
    Y = lambda y: top+(y-50)*s
    m = lambda p: (1916-p[0], p[1])
    L = WOLF_LEFT
    d = f"M{T(L[0][0])}"
    for p, c in L[1:]:
        d += f" C{T(c[0])} {T(c[1])} {T(p)}" if c else f" L{T(p)}"
    d += f" L{T(m(L[-1][0]))}"
    for i in range(len(L)-1, 0, -1):  # right half: mirrored, walked backwards
        p0, c = L[i-1][0], L[i][1]
        d += f" C{T(m(c[1]))} {T(m(c[0]))} {T(m(p0))}" if c else f" L{T(m(p0))}"
    body = f'<path d="{d} Z" fill="{DARK}" stroke="{DARK}" stroke-width="1" stroke-linejoin="round"/>'
    # narrow snout: a point between the eyes widening down to the mouth, nose low on it
    muz = (f'<path d="M{T((958,455))} C{T((940,470))} {T((915,500))} {T((900,530))} '
           f'C{T((880,575))} {T((850,605))} {T((845,635))} C{T((850,695))} {T((900,740))} {T((958,744))} '
           f'C{T((1016,740))} {T((1066,695))} {T((1071,635))} C{T((1066,605))} {T((1036,575))} {T((1016,530))} '
           f'C{T((1001,500))} {T((976,470))} {T((958,455))} Z" fill="{MUZ}"/>')
    nose = f'<ellipse cx="{cx}" cy="{Y(612):.2f}" rx="{52*s:.2f}" ry="{38*s:.2f}" fill="{DARK}"/>'
    er = max(2, 17*0.13)
    eyes = "".join(f'<circle cx="{X(x):.2f}" cy="{Y(437):.2f}" r="{er}" fill="{EYE}"/>'
                   f'<circle cx="{X(x):.2f}" cy="{Y(437)+er*0.1:.2f}" r="{er*0.6}" fill="{DARK}"/>' for x in (855, 1061))
    mouth = (f'<path d="M{T((958,648))} L{T((958,705))}" fill="none" stroke="{DARK}" stroke-width="0.35" stroke-linecap="round"/>'
             f'<path d="M{T((918,690))} Q{T((938,720))} {T((958,705))} Q{T((978,720))} {T((998,690))}" '
             f'fill="none" stroke="{DARK}" stroke-width="0.6" stroke-linecap="round" stroke-linejoin="round"/>')
    return body + muz + nose + mouth + eyes


def mark(couch=COUCH):
    # original couch seen from behind: same armrests and legs (legs sit at the
    # footprint corners, so they do not move); no seat cushions, the back panel
    # runs from the top down to the base
    return (sized(58, hound(58, 37, 14))
        + sized(142, neck(142, 41, 13, 0.42, 0.62) + poodle(142, 41, 13))
        + sized(100, wolf(100, top=8.0)) +
        # legs go behind the armrests and start under their curve, so only the feet show
        f'<rect x="24" y="112" width="9" height="17" rx="2" fill="{DARK}"/>'
        f'<rect x="167" y="112" width="9" height="17" rx="2" fill="{DARK}"/>'
        f'<rect x="12" y="74" width="34" height="46" rx="13" fill="{couch}"/>'
        f'<rect x="154" y="74" width="34" height="46" rx="13" fill="{couch}"/>'
        f'<rect x="30" y="58" width="140" height="62" rx="14" fill="{couch}" stroke="{BG}" stroke-width="2"/>')

def wordmark(x=210, base=98, xh=33.0, track=-1.0, stroke=1.6, width_only=False):
    """'couch' + 'dogs' as glyph paths, scaled so the x-height is xh px, thickened with a same-colour stroke.

    width_only: return the advance width instead, to centre the word."""
    f = TTFont(FONT)
    gs, cmap, hmtx = f.getGlyphSet(), f.getBestCmap(), f["hmtx"]
    xhu = getattr(f["OS/2"], "sxHeight", 0)
    if not xhu:
        bp = BoundsPen(gs); gs[cmap[ord("x")]].draw(bp); xhu = bp.bounds[3]
    s = xh / xhu
    svg, cx = [], x
    for part, col in (("couch", DARK), ("dogs", DOGS_TEXT)):
        d = []
        for ch in part:
            gn = cmap[ord(ch)]
            pen = SVGPathPen(gs)
            gs[gn].draw(TransformPen(pen, (s, 0, 0, -s, cx, base)))
            d.append(pen.getCommands())
            cx += hmtx[gn][0] * s + track
        svg.append(f'<path d="{" ".join(d)}" fill="{col}" stroke="{col}" stroke-width="{stroke}" stroke-linejoin="round"/>')
    return cx - x - track if width_only else "".join(svg)

files = {
 "couchdogs-mark.svg": f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 140">{mark()}</svg>',
 "couchdogs-icon.svg": f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 240"><rect width="240" height="240" rx="52" fill="{BG}"/><g transform="translate(20,40)">{mark()}</g></svg>',
 }
# The banner is cut to the word's real width (it used to be a fixed 640 wide,
# which left a blank strip on the right) with the same margin on both sides,
# and rounded like the icon so it sits as a card on any page.
LOGO_PAD = 30
logo_w = round(LOGO_PAD - 12 + 210 + wordmark(width_only=True) + LOGO_PAD)
files["couchdogs-logo.svg"] = (
    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {logo_w} 140">'
    f'<rect width="{logo_w}" height="140" rx="28" fill="{BG}"/>'
    f'<g transform="translate({LOGO_PAD - 12},4)">{mark()}</g>'
    f'<g transform="translate({LOGO_PAD - 12},0)">{wordmark()}</g></svg>')
# Moonlight's app list stretches every picture to 3:4 (200x267 in AppView.qml)
# and shows the app's name only under its own placeholder, so the box art is
# 3:4 with the word under the dogs.
BOX_XH = 22.0
box_word = wordmark(x=0, base=0, xh=BOX_XH, width_only=True)
files["couchdogs-boxart.svg"] = (
    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 400"><rect width="300" height="400" fill="{BG}"/>'
    f'<g transform="translate(40,104) scale(1.1)">{mark()}</g>'
    f'{wordmark(x=(300 - box_word) / 2, base=316, xh=BOX_XH)}</svg>')
# For dark screens (the TV's home screen): navy dogs vanish on navy and light
# ones lost their faces, so the dogs stay as they are, lit from behind by a
# soft blue like a TV in a dark room. The wider viewBox keeps the glow whole.
GLOW = "#8FD3FF"
files["couchdogs-mark-dark.svg"] = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="-30 -28 260 196"><defs>'
    '<radialGradient id="glow" cx="50%" cy="50%" r="50%">'
    f'<stop offset="0" stop-color="{GLOW}" stop-opacity=".9"/>'
    f'<stop offset=".5" stop-color="{GLOW}" stop-opacity=".45"/>'
    f'<stop offset=".8" stop-color="{GLOW}" stop-opacity=".08"/>'
    f'<stop offset="1" stop-color="{GLOW}" stop-opacity="0"/></radialGradient></defs>'
    f'<ellipse cx="100" cy="60" rx="118" ry="86" fill="url(#glow)"/>{mark()}</svg>')
for n, svg in files.items():
    with open(os.path.join(out, n), "w") as fh:
        fh.write(svg + "\n")
print("written", list(files))
