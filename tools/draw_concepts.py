r"""Draws nine icon concepts for Hindsight (EG Recorder when they were drawn), the way Keyrondo's and Handstream's were made, on Windows' 48 x 48 icon grid:

    brand/icons/<nn-name>/icon.*          on the family's dark tile (EG Player, Freepad, Keyrondo)
                          icon-light.*    on orange, for Windows' light mode
                          bare-dark.*     without a tile, for dark taskbars (MSIX: altform-unplated)
                          bare-light.*    without a tile, for light ones (MSIX: altform-lightunplated)
                          each as .svg (one drawing), .png (512) and .ico (every size Windows asks for)
    brand/icons.png                       all of them side by side, at real sizes
    brand/checks.txt                      what was measured

The tile, paints, bevels and checks are Keyrondo's and Handstream's (EG-PhoneShare/tools/draw_concepts.py); only
the drawings are new.
Up to 48 pixels an icon is drawn anew: bigger shapes, no bevels or shadows, edges on whole pixels.
Needs PySide6 and Microsoft Edge or Chrome:
    python tools\draw_concepts.py            everything
    python tools\draw_concepts.py --sheet    only brand/icons.png, to look at
"""
import math
import subprocess
import sys
import tempfile
from pathlib import Path

from PySide6.QtGui import QColor, QGuiApplication

import icon_parts as base
from icon_parts import Svg, f, poly, tile_path

ROOT = Path(__file__).resolve().parent.parent
BRAND = ROOT / "brand"
FONTS = ROOT / "assets" / "fonts"
# what Windows 11 asks for at 100 to 400 %: title bar and tray, taskbar and search, Start
SIZES = (16, 20, 24, 30, 32, 36, 40, 48, 60, 64, 72, 80, 96, 128, 256)
G = 256 / 48
VARIANTS = ("icon", "icon-light", "bare-dark", "bare-light")


class Draw:
    """One icon at one size. Coordinates are units of the 48 x 48 grid."""

    def __init__(self, size, variant, uid):
        self.size, self.variant, self.s = size, variant, Svg(uid)
        self.small = size <= 48
        self.tiny = size <= 24
        self.bare = variant.startswith("bare")
        # the glyph fills more of a small icon, and more without a tile
        self.k = (1.36 if self.bare else 1.16) if self.small else (1.34 if self.bare else 1.0)
        self.shapes = []   # (role, svg with {paint})
        self.with_tile = True  # False draws the shapes alone, to lie over a tile drawn on its own

    # ---- coordinates
    def p(self, v):
        """Grid unit -> svg unit, on a whole pixel in small icons."""
        v = (24 + (v - 24) * self.k) * G
        if self.small:
            px = 256 / self.size
            v = round(v / px) * px
        return v

    def n(self, v):
        return v * self.k * G

    def xy(self, x, y):
        return (24 + (x - 24) * self.k) * G, (24 + (y - 24) * self.k) * G

    # ---- shapes; a list of svg elements per role
    def rect(self, role, x1, y1, x2, y2, r=2.0, **kw):
        x1, y1, x2, y2 = self.p(x1), self.p(y1), self.p(x2), self.p(y2)
        px = 256 / self.size
        if self.small:
            x2, y2 = max(x2, x1 + px), max(y2, y1 + px)
        self.path(role, base.rect(x1, y1, x2, y2, min(self.n(r), (x2 - x1) / 2, (y2 - y1) / 2)), **kw)

    def poly(self, role, pts, **kw):
        self.path(role, poly([(*self.xy(x, y), self.n(r)) for x, y, r in pts]), **kw)

    def prect(self, role, x1, y1, x2, y2, radii, **kw):
        """A rectangle on whole pixels with its own radius per corner: top left, top right, bottom right, bottom left."""
        x1, y1, x2, y2 = self.p(x1), self.p(y1), self.p(x2), self.p(y2)
        r = [min(self.n(v), (x2 - x1) / 2, (y2 - y1) / 2) for v in radii]
        self.path(role, poly([(x1, y1, r[0]), (x2, y1, r[1]), (x2, y2, r[2]), (x1, y2, r[3])]), **kw)

    def rect_d(self, x1, y1, x2, y2, r):
        """The path of what rect() draws, to cut a gap around it."""
        x1, y1, x2, y2 = self.p(x1), self.p(y1), self.p(x2), self.p(y2)
        return base.rect(x1, y1, x2, y2, min(self.n(r), (x2 - x1) / 2, (y2 - y1) / 2))

    def poly_d(self, pts):
        return poly([(*self.xy(x, y), self.n(r)) for x, y, r in pts])

    def circle(self, role, cx, cy, r, **kw):
        x, y = self.xy(cx, cy)
        r = self.n(r)
        if self.small:
            px = 256 / self.size
            d = max(1, round(2 * r / px))
            r = d * px / 2
            x, y = (round(x / px - d / 2) + d / 2) * px, (round(y / px - d / 2) + d / 2) * px
        self.path(role, f"M{f(x - r)} {f(y)} A{f(r)} {f(r)} 0 1 1 {f(x + r)} {f(y)} A{f(r)} {f(r)} 0 1 1 {f(x - r)} {f(y)} Z", **kw)

    def arc(self, role, cx, cy, r, a1, a2, width, cap="butt", **kw):
        """Clockwise, degrees from the top."""
        def at(a):
            x, y = cx + r * math.sin(math.radians(a)), cy - r * math.cos(math.radians(a))
            return self.xy(x, y)
        (x1, y1), (x2, y2) = at(a1), at(a2)
        rr = self.n(r)
        self.path(role, f"M{f(x1)} {f(y1)} A{f(rr)} {f(rr)} 0 {1 if a2 - a1 > 180 else 0} 1 {f(x2)} {f(y2)}", stroke=self.n(width), cap=cap, **kw)

    def path(self, role, d, stroke=0, cap="round", cut=None, soften=0):
        self.shapes.append((role, d, stroke, cap, cut, soften))

    # ---- paint
    def paint(self, role, box):
        x1, y1, x2, y2 = box
        s, v = self.s, self.variant
        lin = lambda stops: s.linear(stops, x1 + (x2 - x1) * .25, y1, x2 - (x2 - x1) * .25, y2)
        if v == "icon":
            if role == "a":
                return lin([(0, "#ffb070"), (.45, "#ff7a3d"), (1, "#ee4a1c")])
            if role == "g":
                return lin([(0, "#8d8d98"), (1, "#5f5f6a")] if not self.small else [(0, "#a0a0ab"), (1, "#787884")])
            return lin([(0, "#ffffff"), (1, "#d2d2da" if not self.small else "#f4f4f7")])
        if v == "icon-light":
            if role == "a":
                return lin([(0, "#ffffff"), (1, "#fff1e9")])
            if role == "g":
                return lin([(0, "#ffd9c4"), (1, "#f9bd9c")])
            return lin([(0, "#3a3a41"), (1, "#17171a")])
        if v == "bare-dark":
            return lin({"a": [(0, "#ff9c58"), (1, "#f25a22")], "g": [(0, "#a6a6b1"), (1, "#83838f")], "w": [(0, "#ffffff"), (1, "#e2e2e9")]}[role])
        return lin({"a": [(0, "#ee5a1e"), (1, "#c93c10")], "g": [(0, "#83838f"), (1, "#686874")], "w": [(0, "#3a3a41"), (1, "#1b1b1f")]}[role])

    def filt(self, role):
        if self.size < 60:
            return ""
        v = self.variant
        if v.startswith("bare"):
            lo = {"a": "#7a1a00", "g": "#000", "w": "#5c5c68" if v == "bare-dark" else "#000"}[role]
            return f' filter="{self.s.bevel(lo, .45, .35, .16, d=.8, sdy=3, sblur=4)}"'
        if v == "icon-light":
            return f' filter="{self.s.bevel({"a": "#e9b79f", "g": "#c9805c", "w": "#000"}[role], .9 if role != "w" else .35, .5, .34, "#8a1e00", d=.9, sdy=4, sblur=5)}"'
        lo, hi, sh = {"a": ("#8a1e00", .75, .5), "g": ("#000", .35, .45), "w": ("#5c5c68", .9, .45)}[role]
        return f' filter="{self.s.bevel(lo, hi, .5, sh, d=.9, sdy=5, sblur=6)}"'

    def svg(self):
        s, size, u = self.s, self.size, 256 / self.size
        b = ""
        tile = None
        if not self.bare and self.with_tile:
            inset = ({16: 0, 20: 0, 24: 0, 30: 1, 32: 1, 36: 1, 40: 1, 48: 2}[size] * u) if self.small else 12
            tile = tile_path(inset, 52 if self.tiny else 56)
            if self.variant == "icon":
                b += f'<path d="{tile}" fill="{s.linear([(0, "#3a3a41"), (.45, "#222226"), (1, "#131315")], 128, 10, 128, 246)}"/>'
                b += f'<path d="{tile}" fill="{s.radial([(0, "#fff", .10), (1, "#fff", 0)], 96, 0, 190)}"/>'
                if not self.small:
                    b += f'<ellipse cx="112" cy="136" rx="66" ry="66" fill="#ff6a2b" opacity=".26" filter="{s.blur(26)}"/>'
                rim = [(0, "#fff", .62), (.35, "#fff", .16), (.65, "#fff", .10), (1, "#fff", .34)] if not self.small else [(0, "#fff", .5), (.4, "#fff", .22), (.7, "#fff", .18), (1, "#fff", .34)]
            else:
                b += f'<path d="{tile}" fill="{s.linear([(0, "#f06f30"), (.45, "#de4a17"), (1, "#b7280b")], 60, 6, 196, 250)}"/>'
                b += f'<path d="{tile}" fill="{s.radial([(0, "#fff", .14), (1, "#fff", 0)], 84, 0, 180)}"/>'
                rim = [(0, "#fff", .6), (.4, "#fff", .12), (.7, "#fff", .06), (1, "#fff", .3)]
        for role, d, stroke, cap, cut, soften in self.shapes:
            paint = self.paint(role, self.box(role))
            mask = ""
            if cut:   # a gap around something that lies on top
                cd, cw = cut
                mask = s._add("mask", 'maskUnits="userSpaceOnUse" x="-40" y="-40" width="336" height="336"',
                              f'<rect x="-40" y="-40" width="336" height="336" fill="#fff"/><path d="{cd}" fill="#000" stroke="#000" stroke-width="{f(cw)}" stroke-linejoin="round"/>')
            how = f'fill="none" stroke="{paint}" stroke-width="{f(stroke)}" stroke-linecap="{cap}"' if stroke else f'fill="{paint}"'
            if soften:
                how += f' stroke="{paint}" stroke-width="{f(soften)}" stroke-linejoin="round"'
            e = f'<path d="{d}" {how}/>'
            if mask:
                e = f'<g mask="{mask}">{e}</g>'
            b += f'<g{self.filt(role)}>{e}</g>'
        if tile:
            b += f'<path d="{tile}" fill="none" stroke="{s.linear(rim, 40, 10, 216, 246)}" stroke-width="{f(max(6, 2 * u * (.75 if size > 24 else .9)))}"/>'
            b = f'<g clip-path="{s.clip(f"<path d={chr(34)}{tile}{chr(34)}/>")}">{b}</g>'
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 256 256">'
                f'<defs>{s.defs}</defs>{b}</svg>')

    def box(self, role):
        return {"a": (70, 56, 150, 200), "g": (120, 60, 200, 200), "w": (100, 40, 156, 216)}[role]


# ------------------------------------------------------------------------------------------------ the concepts
def circle_d(d, cx, cy, r):
    """The path of what d.circle() draws, to cut a gap around it."""
    x, y = d.xy(cx, cy)
    r = d.n(r)
    if d.small:
        px = 256 / d.size
        n = max(1, round(2 * r / px))
        r = n * px / 2
        x, y = (round(x / px - n / 2) + n / 2) * px, (round(y / px - n / 2) + n / 2) * px
    return f"M{f(x - r)} {f(y)} A{f(r)} {f(r)} 0 1 1 {f(x + r)} {f(y)} A{f(r)} {f(r)} 0 1 1 {f(x - r)} {f(y)} Z"


def ring(d):
    """The record button: a ring round the dot, as on a camera."""
    dot = 9.6 if not d.tiny else 9.4
    d.circle("w", 24, 24, 18.4, cut=(circle_d(d, 24, 24, dot), d.n(4.6 if not d.tiny else 5.6)))
    d.circle("a", 24, 24, dot)


def screen(d):
    """Recording the screen: the dot on a monitor."""
    dot = (24, 19.9, 6.8 if not d.tiny else 7.0)
    d.rect("w", 5, 7.4, 43, 32.4, 3.4 if not d.tiny else 2, cut=(circle_d(d, *dot), d.n(3.0 if not d.tiny else 3.6)))
    if d.tiny:
        d.rect("g", 21, 33.6, 27, 37.4, 0)
        d.rect("g", 14, 37.4, 34, 41, 1)
    else:
        d.poly("g", [(21.2, 34, .4), (26.8, 34, .4), (26.8, 37, .8), (33.6, 37, 1.6), (33.6, 40.6, 1.6),
                     (14.4, 40.6, 1.6), (14.4, 37, 1.6), (21.2, 37, .8)])
    d.circle("a", *dot)


def rewind(d):
    """Back to the moment you missed: rewind, to the dot."""
    h = 9.8 if not d.tiny else 10.4
    dot = (35.8, 24, 7.6 if not d.tiny else 8.0)
    d.poly("w", [(4.6, 24, 1.4), (15.8, 24 - h, 1.6), (15.8, 24 + h, 1.6)])
    d.poly("g", [(16.6, 24, 1.4), (27.8, 24 - h, 1.6), (27.8, 24 + h, 1.6)],
           cut=(circle_d(d, *dot), d.n(3.0 if not d.tiny else 3.6)))
    d.circle("a", *dot)


def again(d):
    """Instant replay: the last minutes come round again, to the dot."""
    cx, cy, r = 24, 25.4, 14.2
    w = 4.2 if not d.tiny else 5.0
    hw = 6.4 if not d.tiny else 7.0
    d.arc("w", cx, cy, r, 0, 290, w, cap="round")
    d.poly("w", [(cx - 8.4, cy - r, .9), (cx + .2, cy - r - hw, 1.0), (cx + .2, cy - r + hw, 1.0)])
    d.circle("a", cx, cy, 6.8 if not d.tiny else 7.4)


def trim(d):
    """The part you keep, between a clip's two handles."""
    t, foot = (3.6, 7.0) if not d.tiny else (4.4, 7.4)
    y1, y2 = 10.6, 37.4

    def bracket(x, s):          # s = 1: "[", -1: "]"
        x2, xf = x + s * t, x + s * foot
        d.poly("w", [(x, y1, 1.6), (xf, y1, .8), (xf, y1 + t, .6), (x2, y1 + t, .6),
                     (x2, y2 - t, .6), (xf, y2 - t, .6), (xf, y2, .8), (x, y2, 1.6)])
    bracket(12, 1)
    bracket(36, -1)
    if d.tiny:
        d.rect("a", 18.4, 17.4, 29.6, 30.6, 1)
        d.rect("g", 4.4, 20, 9.2, 28, 1)
        d.rect("g", 38.8, 20, 43.6, 28, 1)
    else:
        d.rect("a", 18.2, 16.6, 29.8, 31.4, 1.6)
        d.rect("g", 4.4, 20.4, 9.6, 27.6, 1.4)
        d.rect("g", 38.4, 20.4, 43.6, 27.6, 1.4)


def film(d):
    """A frame of film: the moment, kept."""
    x1, y1, x2, y2 = 8.6, 4.6, 39.4, 43.4
    d.rect("g", x1, y1, x2, y2, 3.4 if not d.tiny else 2)
    holes, (hw, hh), inset = (4, (2.8, 4.2), 2.2) if not d.tiny else (3, (3.6, 6.0), 2.0)
    for i in range(holes):
        cy = y1 + (y2 - y1) * (i + .5) / holes
        d.rect("w", x1 + inset, cy - hh / 2, x1 + inset + hw, cy + hh / 2, .8 if not d.tiny else .4)
        d.rect("w", x2 - inset - hw, cy - hh / 2, x2 - inset, cy + hh / 2, .8 if not d.tiny else .4)
    if d.tiny:
        d.rect("a", 16.8, 9.6, 31.2, 38.4, 1)
    else:
        d.rect("a", 16.4, 9.4, 31.6, 38.6, 2)


def marker(d):
    """A pin on the moment, above the timeline."""
    cx, cy, r, tip = 24, 16.4, 10.6, 33.4
    phi = math.acos(r / (tip - cy))
    P = lambda x, y: "{} {}".format(*map(f, d.xy(x, y)))
    rx, ry = cx + r * math.sin(phi), cy + r * math.cos(phi)
    lx = cx - r * math.sin(phi)
    rr = f(d.n(r))
    d.path("a", f"M{P(cx, tip)} L{P(rx, ry)} A{rr} {rr} 0 1 0 {P(lx, ry)} Z")
    d.circle("w", cx, cy, 4.4 if not d.tiny else 4.8)
    d.rect("g", 5, 36.8, 43, 42, 2.6 if not d.tiny else 1.4)


def voice(d):
    """Your voice, tested: a microphone."""
    d.rect("a", 16.6, 4.6, 31.4, 28.6, 7.4)
    w = 3.6 if not d.tiny else 4.4
    d.arc("w", 24, 21, 12.6, 90, 270, w, cap="round")
    top = 21 + 12.6 + w / 2 - .4
    if d.tiny:
        d.rect("g", 21.8, top, 26.2, 39.6, 0)
        d.rect("g", 14.8, 39.4, 33.2, 43.4, 1)
    else:
        d.poly("g", [(22.2, top, .2), (25.8, top, .2), (25.8, 39.4, .6), (32.4, 39.4, 1.8), (32.4, 43.2, 1.8),
                     (15.6, 43.2, 1.8), (15.6, 39.4, 1.8), (22.2, 39.4, .6)])


def stack(d):
    """Every clip, kept: a stack of them, the newest in front."""
    rad = 3.2 if not d.tiny else 2
    back, mid, front = (17, 8, 43, 26, rad), (11, 15, 37, 33, rad), (5, 22, 31, 40, rad + .2)
    gap = d.n(3.0 if not d.tiny else 3.6)
    d.rect("g", *back, cut=(d.rect_d(*mid), gap))
    d.rect("w", *mid, cut=(d.rect_d(*front), gap))
    tri = [(14.2, 26.2, .9), (14.2, 35.8, .9), (22.8, 31, .9)] if not d.tiny else [(13.8, 25.6, .5), (13.8, 36.4, .5), (23.2, 31, .5)]
    d.rect("a", *front, cut=(d.poly_d(tri), .01))


CONCEPTS = [
    ("01-ring", ring, "Ring", "The record button, as on a camera", "Glimpsewright"),
    ("02-screen", screen, "Screen", "The dot on your screen", "Replaylumen"),
    ("03-rewind", rewind, "Rewind", "Back to the moment you missed", "Rewindlight"),
    ("04-again", again, "Again", "Instant replay: it comes round again", "Encorelight"),
    ("05-trim", trim, "Trim", "The part you keep, between its handles", "Cliplantern"),
    ("06-film", film, "Film", "A frame of film, kept", "Reelmotif"),
    ("07-marker", marker, "Marker", "A pin on the moment", "Momentrondo"),
    ("08-voice", voice, "Voice", "Your voice, tested", "Cuelantern"),
    ("09-stack", stack, "Stack", "Every clip, the newest in front", "Hindlight"),
]


# How far each drawing reaches from the middle, in grid units: it is scaled down to fit inside the tile's rim, and,
# without a tile, to leave Microsoft's margin (4 px of 256) around it.
EXTENT = {"ring": 18.4, "screen": 19.0, "rewind": 19.4, "again": 19.4, "trim": 19.6, "film": 19.4, "marker": 19.0,
          "voice": 19.4, "stack": 19.0}


def draw(fn, size, variant, uid):
    d = Draw(size, variant, uid)
    d.k *= min(1.0, (16.8 if d.bare else 19.2) / EXTENT.get(fn.__name__, 17.0))
    fn(d)
    return d.svg()


# ------------------------------------------------------------------------------------------------ checks
def lum(c):
    g = lambda v: v / 12.92 if v <= .03928 else ((v + .055) / 1.055) ** 2.4
    return .2126 * g(c.redF()) + .7152 * g(c.greenF()) + .0722 * g(c.blueF())


def ratio(a, b):
    x, y = max(a, b), min(a, b)
    return (x + .05) / (y + .05)


def on(img, bg):
    """Luminance of every pixel that is the icon's, on a background."""
    out = []
    b = QColor(bg)
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            a = c.alphaF()
            if a < .5:
                continue
            m = QColor.fromRgbF(c.redF() * a + b.redF() * (1 - a), c.greenF() * a + b.greenF() * (1 - a), c.blueF() * a + b.blueF() * (1 - a))
            out.append(lum(m))
    return out


def bbox(img):
    xs = [x for x in range(img.width()) for y in range(img.height()) if img.pixelColor(x, y).alpha() > 40]
    ys = [y for y in range(img.height()) for x in range(img.width()) if img.pixelColor(x, y).alpha() > 40]
    return min(xs), min(ys), max(xs), max(ys)


def checks(images):
    lines, bad = [], 0
    dark, light = "#202020", "#f3f3f3"
    lines.append("Share of each icon with a contrast of at least 3:1 against the taskbar, at 48 px (Microsoft: at least half)")
    for key, _, name, *_ in CONCEPTS:
        row = []
        for variant, bg in (("bare-dark", dark), ("bare-light", light), ("icon", light), ("icon-light", light), ("icon", dark)):
            l = on(images[key, variant, 48], bg)
            share = sum(ratio(v, lum(QColor(bg))) >= 3 for v in l) / len(l)
            row.append(f"{variant} on {'dark' if bg == dark else 'light'} {share:4.0%}")
            if variant.startswith("bare") and share < .5:
                bad += 1
        lines.append(f"  {name:12} " + "   ".join(row))
    lines.append("Margin around the bare glyph at 256 px: left, top, right, bottom (at least 4), and how far its middle is from the icon's")
    for key, _, name, *_ in CONCEPTS:
        x1, y1, x2, y2 = bbox(images[key, "bare-dark", 256])
        m = (x1, y1, 255 - x2, 255 - y2)
        off = ((x1 + x2) / 2 - 127.5, (y1 + y2) / 2 - 127.5)
        lines.append(f"  {name:12} {m}   middle off by {off[0]:+.1f}, {off[1]:+.1f}")
        if min(m) < 4 or max(map(abs, off)) > 10:
            bad += 1
    lines.append("How different any two icons are at 16 px in shades of grey (mean of 255, the closest pair)")
    tiny = {}
    for key, _, name, *_ in CONCEPTS:
        im = images[key, "icon", 16]
        tiny[name] = [lum(im.pixelColor(x, y)) ** (1 / 2.2) * 255 if im.pixelColor(x, y).alpha() > 100 else 32 for y in range(16) for x in range(16)]
    pairs = sorted((sum(abs(p - q) for p, q in zip(tiny[a], tiny[b])) / 256, a, b) for a in tiny for b in tiny if a < b)
    for v, a, b in pairs[:3]:
        lines.append(f"  {v:5.1f}  {a} / {b}")
    if pairs[0][0] < 12:
        bad += 1
    lines.append(f"{len(CONCEPTS)} icons x {len(VARIANTS)} variants x {len(SIZES)} sizes; {bad} problems")
    return lines, bad


def sheet(path):
    """The preview: every icon large, in its four variants, and at real sizes."""
    uid = [0]

    def im(key, variant, size):
        uid[0] += 1
        fn = next(c[1] for c in CONCEPTS if c[0] == key)
        return draw(fn, size, variant, f"p{uid[0]}_")

    cards = ""
    for key, _, name, what, goes in CONCEPTS:
        small = lambda v: "".join(f'<span class=i>{im(key, v, n)}</span>' for n in (48, 32, 24, 16))
        cards += (f'<div class=card><div class=big>{im(key, "icon", 168)}</div><div class=side>'
                  f'<div class=pair>{im(key, "icon-light", 80)}<span class="chip d">{im(key, "bare-dark", 64)}</span><span class="chip l">{im(key, "bare-light", 64)}</span></div>'
                  f'<div class="bar d">{small("icon")}<i></i>{small("bare-dark")}</div><div class="bar l">{small("icon-light")}<i></i>{small("bare-light")}</div></div>'
                  f'<div class=t><b>{key[:2]}&ensp;{name}</b><span>{what}</span></div><div class=n>{goes}</div></div>')
    strip = lambda v: "".join(f'<span class=i>{im(c[0], v, 24)}</span>' for c in CONCEPTS)
    titles = lambda v: "".join(f'<span class=i>{im(c[0], v, 16)}</span>' for c in CONCEPTS)
    html = f"""<!doctype html><meta charset=utf-8><style>
@font-face{{font-family:'EG Tessel';src:url('{(FONTS / 'EGTessel-Regular.ttf').as_uri()}')}}
@font-face{{font-family:'EG Tessel';font-weight:600;src:url('{(FONTS / 'EGTessel-SemiBold.ttf').as_uri()}')}}
body{{margin:0;background:#151517;color:#d8d8dc;font:14px 'EG Tessel','Segoe UI';width:1740px}}
.grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:18px;padding:26px}}
.card{{background:#1d1d20;border:1px solid #2f2f34;border-radius:14px;padding:18px;display:grid;grid-template-columns:176px 1fr;gap:6px 18px}}
.big{{line-height:0}} .side{{display:flex;flex-direction:column;gap:8px;justify-content:space-between}}
.pair{{display:flex;gap:10px;align-items:center;line-height:0}}
.chip{{width:80px;height:80px;border-radius:12px;display:flex;align-items:center;justify-content:center}}
.d{{background:#202020}} .l{{background:#f3f3f3}} .chip.d{{border:1px solid #333;box-sizing:border-box}}
.bar{{display:flex;align-items:center;gap:6px;height:56px;border-radius:10px;padding:0 10px;line-height:0}} .bar.d{{border:1px solid #333}} .bar i{{flex:1}}
.i svg{{display:block}} .t{{grid-column:1/3;display:flex;justify-content:space-between;padding-top:8px}} .t b{{color:#fff;font-size:16px;font-weight:600}} .t span{{color:#9a9aa3}} .n{{grid-column:1/3;color:#ff9a66;font-size:15px}}
.foot{{display:flex;gap:18px;padding:0 26px 26px}} .task{{flex:1;display:flex;gap:22px;align-items:center;height:48px;border-radius:10px;padding:0 20px;line-height:0}} .task.d{{border:1px solid #333}}
.lab{{padding:0 26px 8px;color:#8b8b93}}
</style><div class=grid>{cards}</div><div class=lab>At real size: taskbar (24 px) and title bars (16 px), with and without a tile</div>
<div class=foot><div class="task d">{strip("icon")}</div><div class="task l">{strip("icon-light")}</div></div>
<div class=foot><div class="task d">{strip("bare-dark")}</div><div class="task l">{strip("bare-light")}</div></div>
<div class=foot><div class="task d">{titles("icon")}<span style="width:20px"></span>{titles("bare-dark")}</div><div class="task l">{titles("icon-light")}<span style="width:20px"></span>{titles("bare-light")}</div></div>"""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        page = Path(tmp, "sheet.html")
        page.write_text(html, encoding="utf-8")
        base.shoot(["--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars", f"--user-data-dir={Path(tmp, 'profile')}",
                    "--force-device-scale-factor=1", "--window-size=1740,1286", page.as_uri()], path)


def main():
    QGuiApplication.instance() or QGuiApplication(["draw_concepts", "-platform", "offscreen"])
    BRAND.mkdir(exist_ok=True)
    if "--sheet" in sys.argv:
        sheet(BRAND / "icons.png")
        return 0
    jobs = {}
    for key, fn, *_ in CONCEPTS:
        for v in VARIANTS:
            for n in SIZES + (512,):
                jobs[key, v, n] = (draw(fn, n, v, f"c{len(jobs)}_"), n)
    images = {}
    keys = list(jobs)
    per = 4 * (len(SIZES) + 1)
    for i in range(0, len(keys), per):   # an icon at a time: one page must not get too tall
        images.update(base.render({k: jobs[k] for k in keys[i:i + per]}))
    for key, fn, *_ in CONCEPTS:
        folder = BRAND / "icons" / key
        folder.mkdir(parents=True, exist_ok=True)
        for v in VARIANTS:
            base.write_ico(folder / f"{v}.ico", [images[key, v, n] for n in SIZES])
            images[key, v, 512].save(str(folder / f"{v}.png"))
            (folder / f"{v}.svg").write_text(draw(fn, 512, v, "e"), encoding="utf-8")
    lines, bad = checks(images)
    (BRAND / "checks.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    sheet(BRAND / "icons.png")
    return bad


if __name__ == "__main__":
    raise SystemExit(main() and 1)
