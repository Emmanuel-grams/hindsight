"""What the icon scripts share: shapes, paints, and rendering with Microsoft Edge or Chrome, headless. Needs PySide6.

Taken from Handstream (EG-PhoneShare/tools/icon_parts.py), which took it from Keyrondo.
"""
import math
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage



def f(v):
    return f"{v:.2f}".rstrip("0").rstrip(".")


def tile_path(inset=12.0, r=56.0):
    """Rounded square with continuous-curvature corners."""
    w = 256 - 2 * inset
    curve = [(1.52866483, 0), (1.08849323, 0), (.86840689, 0), (.66993427, .065496), (.63149399, .074911),
             (.37282392, .16905899), (.16905899, .37282392), (.074911, .63149399), (0, .86840689), (0, 1.08849323),
             (0, 1.52866483)]

    def corner(turns):
        out = []
        for dx, dy in curve:
            x, y = w / 2 - dx * r, dy * r - w / 2
            for _ in range(turns):
                x, y = -y, x
            out.append(f"{f(x + 128)} {f(y + 128)}")
        return "L{} C{} {} {} L{} C{} {} {} C{} {} {}".format(*out)
    return "M" + " ".join(corner(k) for k in range(4))[1:] + " Z"


def poly(pts):
    """Polygon with a radius per corner: (x, y, r)."""
    out = []
    for i, (x, y, r) in enumerate(pts):
        (x0, y0, _), (x1, y1, _) = pts[i - 1], pts[(i + 1) % len(pts)]
        ax, ay, bx, by = x0 - x, y0 - y, x1 - x, y1 - y
        la, lb = math.hypot(ax, ay), math.hypot(bx, by)
        ang = math.acos(max(-1, min(1, (ax * bx + ay * by) / la / lb)))
        d = min(r / math.tan(ang / 2), la * .49, lb * .49)
        r = d * math.tan(ang / 2)
        out.append(f"{'L' if out else 'M'}{f(x + ax / la * d)} {f(y + ay / la * d)} A{f(r)} {f(r)} 0 0 "
                   f"{1 if ax * by - ay * bx < 0 else 0} {f(x + bx / lb * d)} {f(y + by / lb * d)}")
    return " ".join(out) + " Z"


def rect(x1, y1, x2, y2, r):
    return poly([(x1, y1, r), (x2, y1, r), (x2, y2, r), (x1, y2, r)])


class Svg:
    def __init__(self, uid):
        self.uid, self.defs, self.n = uid, "", 0

    def _add(self, tag, attrs, inner):
        self.n += 1
        self.defs += f'<{tag} id="{self.uid}{self.n}" {attrs}>{inner}</{tag}>'
        return f"url(#{self.uid}{self.n})"

    @staticmethod
    def _stops(stops):
        return "".join(f'<stop offset="{o}" stop-color="{c}" stop-opacity="{(a or [1])[0]}"/>' for o, c, *a in stops)

    def linear(self, stops, x1, y1, x2, y2):
        return self._add("linearGradient", f'gradientUnits="userSpaceOnUse" x1="{f(x1)}" y1="{f(y1)}" x2="{f(x2)}" y2="{f(y2)}"',
                         self._stops(stops))

    def radial(self, stops, cx, cy, r):
        return self._add("radialGradient", f'gradientUnits="userSpaceOnUse" cx="{cx}" cy="{cy}" r="{r}"', self._stops(stops))

    def clip(self, inner):
        return self._add("clipPath", "", inner)

    def blur(self, sd):
        return self._add("filter", 'filterUnits="userSpaceOnUse" x="-60" y="-60" width="376" height="376" '
                         'color-interpolation-filters="sRGB"', f'<feGaussianBlur stdDeviation="{sd}"/>')

    def bevel(self, lo, hi_op, lo_op, sh, shc="#000", d=1.0, sdy=6, sblur=7):
        """Lit top edge, shaded bottom edge and two drop shadows (contact + ambient)."""
        def edge(dx, dy, color, op, name):
            return (f'<feOffset in="b" dx="{f(dx)}" dy="{f(dy)}" result="o"/><feComposite in="SourceAlpha" in2="o" '
                    f'operator="out" result="m"/><feFlood flood-color="{color}" flood-opacity="{op}"/>'
                    f'<feComposite in2="m" operator="in" result="{name}"/>')

        def shadow(blur, dy, op, name):
            return (f'<feGaussianBlur in="SourceAlpha" stdDeviation="{blur}"/><feOffset dy="{dy}" result="s"/>'
                    f'<feFlood flood-color="{shc}" flood-opacity="{op:.2f}"/><feComposite in2="s" operator="in" result="{name}"/>')
        return self._add(
            "filter", 'filterUnits="userSpaceOnUse" x="-40" y="-40" width="336" height="336" color-interpolation-filters="sRGB"',
            f'<feGaussianBlur in="SourceAlpha" stdDeviation="{f(1.3 * d)}" result="b"/>'
            + edge(.6 * d, 2.4 * d, "#fff", hi_op, "hi") + edge(-.6 * d, -3.12 * d, lo, lo_op, "lo")
            + shadow(sblur, sdy, sh, "sa") + shadow(1.6, 1.6, sh * .7, "sb")
            + '<feMerge>' + "".join(f'<feMergeNode in="{n}"/>' for n in ("sa", "sb", "SourceGraphic", "lo", "hi")) + '</feMerge>')


def browser():
    for base in (os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", ""), os.environ.get("LOCALAPPDATA", "")):
        for exe in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
            if base and os.path.exists(os.path.join(base, exe)):
                return os.path.join(base, exe)
    sys.exit("Microsoft Edge or Chrome is needed to render the icon")


def shoot(args, shot, timeout=120):
    """Runs the browser for a screenshot and waits for the file: Edge's launcher can return before its
    headless page has written it."""
    import time

    shot = Path(shot)
    if shot.exists():
        shot.unlink()
    subprocess.run([browser(), *args, f"--screenshot={shot}"], check=True, timeout=timeout,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    end, size = time.monotonic() + timeout, -1
    while time.monotonic() < end:
        if shot.exists() and shot.stat().st_size == size and size > 0:
            return
        size = shot.stat().st_size if shot.exists() else -1
        time.sleep(0.5)
    sys.exit(f"the browser wrote no picture to {shot}")


def render(jobs):
    """{key: (svg, size)} -> {key: QImage}, all drawn on one transparent page."""
    html, rects, x, y, row = "", {}, 0, 0, 0
    width = 1100
    for key, (svg, size) in jobs.items():
        if x + size > width:
            x, y, row = 0, y + row + 8, 0
        html += f'<div style="position:absolute;left:{x}px;top:{y}px;line-height:0">{svg}</div>'
        rects[key] = (x, y, size)
        x, row = x + size + 8, max(row, size)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        page, shot = Path(tmp, "icons.html"), Path(tmp, "icons.png")
        page.write_text(f"<!doctype html><meta charset=utf-8><style>body{{margin:0}}</style>{html}", encoding="utf-8")
        shoot(["--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars",
               f"--user-data-dir={Path(tmp, 'profile')}", "--force-device-scale-factor=1",
               "--default-background-color=00000000", f"--window-size={width},{y + row}", page.as_uri()], shot)
        img = QImage(str(shot))
    if img.isNull():
        sys.exit("the browser produced no image")
    return {k: img.copy(rx, ry, n, n).convertToFormat(QImage.Format_ARGB32) for k, (rx, ry, n) in rects.items()}


def png(img):
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def write_ico(path, images):
    blobs = [(i.width(), png(i)) for i in images]
    out, offset = struct.pack("<HHH", 0, 1, len(blobs)), 6 + 16 * len(blobs)
    for n, data in blobs:
        out += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(out + b"".join(d for _, d in blobs))
