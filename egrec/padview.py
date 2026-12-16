"""The command history drawn: a column of lines, the newest on top, each with how many frames it lasted, the direction
(an arrow, or a number in the 1–9 notation) and the buttons held, as fighting games show it in training mode.

One drawing serves everything, so what's seen is what's saved: the live window over the game (LiveView), the clip
editor's player, and saves, where burn() draws one small picture for each change and FFmpeg lays them over the video
in turn, with a second run of small pictures for the newest line's frames counting up.

The buttons look as Settings › Keys › Controller › Button pictures says: a built-in set (Xbox, PlayStation shapes, or
plain names), with any button given words ("LP") or a picture of your own instead. Pictures are copied into
Hindsight's folder as PNGs, so they keep working if the originals move."""
from __future__ import annotations

import ctypes
import json
import os
import re
import zipfile
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QGuiApplication, QImage, QImageReader, QPainter, QPainterPath,
                           QPen, QPolygonF)
from PySide6.QtWidgets import QWidget

from . import padlog, paths
from .i18n import tr

SETS = [("xbox", tr("Xbox")), ("playstation", tr("PlayStation shapes")), ("names", tr("Plain names"))]
DIRECTIONS = ["Up", "Down", "Left", "Right"]
HID_MAX = 32
SIZES = [("s", tr("Small"), 0.026), ("m", tr("Medium"), 0.034), ("l", tr("Large"), 0.044)]
SIZE = {k: v for k, _n, v in SIZES}
NOTATIONS = [("arrows", tr("Arrows")), ("numbers", tr("Numbers (1–9)"))]
PICTURE_PX = 128            # a picture of your own is kept this tall (a line on a 4K video is at most ~110)
PICTURE_TYPES = (".png", ".svg", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")

_XBOX_COL = {"A": "#3fa83b", "B": "#d8452e", "X": "#2d72d2", "Y": "#e5b31c"}
_PS = {"A": ("cross", "#7aa8e8"), "B": ("ring", "#ef6464"), "X": ("square", "#e98fc0"), "Y": ("triangle", "#3fc2a0")}
_PS_NAMES = {"LB": "L1", "RB": "R1", "LT": "L2", "RT": "R2", "View": "Create", "Menu": "Options", "LS": "L3", "RS": "R3"}
_ARROW_DEG = {1: 0, 9: 45, 8: 90, 10: 135, 2: 180, 6: 225, 4: 270, 5: 315}     # dirs -> degrees clockwise from up
_NUMPAD = {0: "5", 1: "8", 9: "9", 8: "6", 10: "3", 2: "2", 6: "1", 4: "4", 5: "7"}


def button_keys(kind: str, buttons: int) -> list[str]:
    """The buttons held, as the names their looks are kept under: "A", "LT"… for XInput, "#1"… for others."""
    if kind == "xinput":
        return [padlog.XBOX[i] for i in range(12) if buttons >> i & 1]
    return [f"#{i + 1}" for i in range(HID_MAX) if buttons >> i & 1]


def all_keys(hid_buttons: int = 0) -> list[str]:
    """Every look that can be set: the Xbox buttons, the four directions, then a stick's numbered buttons."""
    return [*padlog.XBOX, *DIRECTIONS, *[f"#{i + 1}" for i in range(hid_buttons)]]


def key_name(key: str) -> str:
    """A button's name as the Button pictures window shows it. (The directions have words of their own: the editor's
    "Down" is the zoom's place, translated as "vertical".)"""
    return tr("Button {n}", n=key[1:]) if key.startswith("#") else \
        {"Up": tr("D-pad up"), "Down": tr("D-pad down"), "Left": tr("D-pad left"),
         "Right": tr("D-pad right")}.get(key, key)


def pictures_dir() -> Path:
    return paths.data_dir() / "buttons"


def _dirs_clean(dirs: int) -> int:
    """Up with down, or left with right (a hitbox sends both): shown as sent, but an arrow can only go one way, so
    the pair cancels in the arrow (the numbers say 5 for it, as the games do)."""
    if dirs & 3 == 3:
        dirs &= ~3
    if dirs & 12 == 12:
        dirs &= ~12
    return dirs


class Look:
    """How each button looks, from the settings: the set, and the words or pictures of your own."""

    def __init__(self, settings=None, chosen: str | None = None, custom: dict | None = None):
        self.set = chosen or (settings["inputs_set"] if settings is not None else "xbox")
        if self.set not in {k for k, _ in SETS}:
            self.set = "xbox"
        self.custom = dict(custom if custom is not None else (settings["inputs_looks"] if settings is not None else {}))
        self._pics: dict[str, QImage | None] = {}
        self.font = QFont()
        self.font.setFamily("EG Tessel")
        self.font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)

    def picture(self, key: str) -> QImage | None:
        c = self.custom.get(key)
        if not isinstance(c, dict) or not c.get("picture"):
            return None
        if key not in self._pics:
            img = QImage(str(pictures_dir() / Path(str(c["picture"])).name))
            self._pics[key] = None if img.isNull() else img
        return self._pics[key]

    def words(self, key: str) -> str:
        c = self.custom.get(key)
        return str(c.get("text", ""))[:6] if isinstance(c, dict) else ""

    # ---------------------------------------------------------------- one button
    def draw_button(self, p: QPainter, r: QRectF, key: str):
        img = self.picture(key)
        if img is not None:
            s = min(r.width() / max(1, img.width()), r.height() / max(1, img.height()))
            w, h = img.width() * s, img.height() * s
            p.drawImage(QRectF(r.center().x() - w / 2, r.center().y() - h / 2, w, h), img)
            return
        words = self.words(key)
        if words:
            self._pill(p, r, words, None)
            return
        if key.startswith("#"):
            self._pill(p, r, key[1:], None)
        elif key in DIRECTIONS:
            self.draw_dirs(p, r, {"Up": 1, "Down": 2, "Left": 4, "Right": 8}[key], "arrows", custom=False)
        elif self.set == "xbox" and key in _XBOX_COL:
            self._disc(p, r, key, QColor(_XBOX_COL[key]))
        elif self.set == "playstation" and key in _PS:
            self._ps(p, r, *_PS[key])
        elif self.set == "playstation":
            self._pill(p, r, _PS_NAMES.get(key, key), None)
        else:
            self._pill(p, r, key, None)

    def _text(self, p: QPainter, r: QRectF, text: str, colour: QColor, fill: float = 0.62):
        f = QFont(self.font)
        f.setWeight(QFont.Weight.DemiBold)
        f.setPixelSize(max(6, int(r.height() * fill)))
        fm = QFontMetricsF(f)
        w = fm.horizontalAdvance(text)
        if w > r.width() * 0.86:
            f.setPixelSize(max(5, int(f.pixelSize() * r.width() * 0.86 / max(1.0, w))))
        p.setFont(f)
        p.setPen(colour)
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)

    def _disc(self, p: QPainter, r: QRectF, letter: str, colour: QColor):
        d = min(r.width(), r.height())
        c = QRectF(r.center().x() - d / 2, r.center().y() - d / 2, d, d)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(18, 18, 20, 235))
        p.drawEllipse(c)
        p.setBrush(colour)
        p.drawEllipse(c.adjusted(d * 0.09, d * 0.09, -d * 0.09, -d * 0.09))
        self._text(p, c, letter, QColor(255, 255, 255) if letter != "Y" else QColor(30, 24, 8), 0.56)

    def _pill(self, p: QPainter, r: QRectF, text: str, colour: QColor | None):
        f = QFont(self.font)
        f.setWeight(QFont.Weight.DemiBold)
        f.setPixelSize(max(6, int(r.height() * 0.5)))
        w = max(r.height(), min(r.width() * 1.0, QFontMetricsF(f).horizontalAdvance(text) + r.height() * 0.5))
        c = QRectF(r.center().x() - w / 2, r.top() + r.height() * 0.08, w, r.height() * 0.84)
        p.setPen(QPen(QColor(255, 255, 255, 90), max(1.0, r.height() * 0.05)))
        p.setBrush(colour or QColor(44, 44, 50, 235))
        p.drawRoundedRect(c, c.height() * 0.3, c.height() * 0.3)
        self._text(p, c, text, QColor(240, 240, 244), 0.6)

    def _ps(self, p: QPainter, r: QRectF, shape: str, colour: str):
        d = min(r.width(), r.height())
        c = QRectF(r.center().x() - d / 2, r.center().y() - d / 2, d, d)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(22, 22, 26, 240))
        p.drawEllipse(c)
        p.setBrush(Qt.BrushStyle.NoBrush)
        pen = QPen(QColor(colour), d * 0.1)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        k = d * 0.24
        cx, cy = c.center().x(), c.center().y()
        if shape == "cross":
            p.drawLine(QPointF(cx - k, cy - k), QPointF(cx + k, cy + k))
            p.drawLine(QPointF(cx - k, cy + k), QPointF(cx + k, cy - k))
        elif shape == "ring":
            p.drawEllipse(QPointF(cx, cy), k * 1.05, k * 1.05)
        elif shape == "square":
            p.drawRect(QRectF(cx - k * 0.95, cy - k * 0.95, k * 1.9, k * 1.9))
        else:
            p.drawPolygon(QPolygonF([QPointF(cx, cy - k * 1.15), QPointF(cx + k * 1.1, cy + k * 0.8),
                                     QPointF(cx - k * 1.1, cy + k * 0.8)]))

    # ---------------------------------------------------------------- the direction
    def draw_dirs(self, p: QPainter, r: QRectF, dirs: int, notation: str, custom: bool = True):
        dirs = _dirs_clean(dirs)
        d = min(r.width(), r.height())
        c = QRectF(r.center().x() - d / 2, r.center().y() - d / 2, d, d)
        if notation == "numbers":
            self._text(p, c, _NUMPAD.get(dirs, "5"), QColor(255, 255, 255) if dirs else QColor(255, 255, 255, 120), 0.72)
            return
        if not dirs:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 110))
            p.drawEllipse(c.center(), d * 0.09, d * 0.09)
            return
        deg = _ARROW_DEG.get(dirs, 0)
        if custom:
            card = {1: "Up", 2: "Down", 4: "Left", 8: "Right"}.get(dirs)
            img = self.picture(card) if card else None
            if img is not None:
                deg = 0                             # a direction with a picture of its own
            else:
                img = self.picture("Up")            # the others: the Up picture, turned
            if img is not None:
                p.save()
                p.translate(c.center())
                p.rotate(deg)
                s = d / max(img.width(), img.height())
                w, h = img.width() * s, img.height() * s
                p.drawImage(QRectF(-w / 2, -h / 2, w, h), img)
                p.restore()
                return
        p.save()
        p.translate(c.center())
        p.rotate(deg)
        a = d * 0.42
        path = QPainterPath()
        path.moveTo(0, -a)
        path.lineTo(a * 0.78, -a * 0.05)
        path.lineTo(a * 0.3, -a * 0.05)
        path.lineTo(a * 0.3, a * 0.86)
        path.lineTo(-a * 0.3, a * 0.86)
        path.lineTo(-a * 0.3, -a * 0.05)
        path.lineTo(-a * 0.78, -a * 0.05)
        path.closeSubpath()
        p.setPen(QPen(QColor(0, 0, 0, 170), d * 0.06))
        p.setBrush(QColor(255, 255, 255))
        p.drawPath(path)
        p.restore()


# ---------------------------------------------------------------- the column

class Style:
    """Where and how big: from the editor's fold, or the live window's settings."""

    def __init__(self, side: str = "left", size: str = "m", lines: int = 12, counts: bool = True,
                 notation: str = "arrows"):
        self.side = side if side in ("left", "right") else "left"
        self.size = size if size in SIZE else "m"
        self.lines = max(3, min(30, int(lines)))
        self.counts = bool(counts)
        self.notation = notation if notation in ("arrows", "numbers") else "arrows"


def geometry(W: float, H: float, st: Style) -> dict:
    """The column's place on a W × H picture, and its parts: {x, y, w, h, row, pad, count_w, icon, lines}."""
    row = max(10.0, round(min(W, H) * SIZE[st.size]))
    pad = round(row * 0.28)
    count_w = round(row * 1.25) if st.counts else 0
    icon = round(row * 0.84)
    w = pad + count_w + (round(pad * 0.6) if st.counts else 0) + icon + round(pad * 0.8) + 5 * (icon + round(row * 0.1)) + pad
    margin = round(min(W, H) * 0.03)
    room = max(1, int((H - 2 * margin - 2 * pad) // row))
    lines = min(st.lines, room)
    h = lines * row + 2 * pad
    x = margin if st.side == "left" else W - w - margin
    y = min(round(H * 0.16), max(margin, H - margin - h))
    return {"x": int(x), "y": int(y), "w": int(w), "h": int(h), "row": row, "pad": pad, "count_w": count_w,
            "icon": icon, "lines": lines}


def draw(p: QPainter, ox: float, oy: float, g: dict, lines: list[tuple[int, int, int]], look: Look, st: Style,
         kind: str = "xinput", top_count: bool = True):
    """The column at (ox, oy) of geometry g: lines newest first (dirs, buttons, frames). top_count False leaves the
    newest line's number out (a save lays it on from its own pictures, counting up)."""
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    row, pad, icon = g["row"], g["pad"], g["icon"]
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(10, 10, 12, 150))
    p.drawRoundedRect(QRectF(ox, oy, g["w"], g["h"]), row * 0.32, row * 0.32)
    if not lines:
        return
    f = QFont(look.font)
    f.setPixelSize(max(6, int(row * 0.56)))
    f.setWeight(QFont.Weight.DemiBold)
    f.setFeature(QFont.Tag("tnum"), 1)
    for n, (dirs, buttons, frames) in enumerate(lines[:g["lines"]]):
        y = oy + pad + n * row
        if n == 0:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 26))
            p.drawRoundedRect(QRectF(ox + pad * 0.4, y, g["w"] - pad * 0.8, row), row * 0.2, row * 0.2)
        x = ox + pad
        if st.counts:
            if n or top_count:
                p.setFont(f)
                p.setPen(QColor(255, 255, 255, 235 if n == 0 else 190))
                p.drawText(QRectF(x, y, g["count_w"], row), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                           str(frames))
            x += g["count_w"] + round(pad * 0.6)
        yc = y + (row - icon) / 2
        look.draw_dirs(p, QRectF(x, yc, icon, icon), dirs, st.notation)
        x += icon + round(pad * 0.8)
        keys = button_keys(kind, buttons)
        room = ox + g["w"] - pad - x
        step = icon + round(row * 0.1)
        if keys and len(keys) * step > room:
            step = room / len(keys)
        for k in keys:
            look.draw_button(p, QRectF(x, yc, min(icon, step), icon), k)
            x += step


def count_cell(g: dict) -> tuple[int, int, int, int]:
    """The newest line's number: (x, y, w, h) inside the column."""
    return int(g["pad"]), int(g["pad"]), int(g["count_w"]), int(g["row"])


def draw_count(p: QPainter, w: int, h: int, n: int, look: Look, row: float):
    f = QFont(look.font)
    f.setPixelSize(max(6, int(row * 0.56)))
    f.setWeight(QFont.Weight.DemiBold)
    f.setFeature(QFont.Tag("tnum"), 1)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setFont(f)
    p.setPen(QColor(255, 255, 255, 235))
    p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(n))


# ---------------------------------------------------------------- in a save

def burn(data: dict, dev: int, W: int, H: int, st: Style, look: Look, folder: str, length: float,
         fps: float = 60.0) -> dict | None:
    """The pictures for a save, in folder: one column for each change (p.txt lists them with how long each shows)
    and, with frame counts, the newest line's number counting up (c.txt). Times are the saved video's; the counts are
    the game's frames (data["speed"]: slow motion counts slower). Returns where they go: {panels, counts, x, y, cx, cy}
    or None when this controller did nothing in it. Nothing comes after the video's last frame (fps: the save's):
    the overlay would make frames of its own for it."""
    evs = padlog.device_events(data, dev)
    import math
    fps = max(1.0, float(fps or 60.0))
    length = max(0.0, (math.ceil(length * fps - 1e-6) - 1) / fps) + 0.0002
    if not evs or not any(d or b for _t, d, b in evs):
        return None
    kind = str((data.get("devices", {}).get(str(dev)) or {}).get("kind") or ("xinput" if dev < 16 else "hid"))
    speed = max(0.05, float(data.get("speed", 1.0) or 1.0))
    g = geometry(W, H, st)
    times = [t for t, _d, _b in evs]
    os.makedirs(folder, exist_ok=True)
    marks: list[tuple[float, str]] = []

    def save(img: QImage, name: str):
        if not img.save(os.path.join(folder, name), "PNG", 1):
            raise OSError(tr("The command history's pictures couldn't be written."))

    def panel(lines) -> QImage:
        img = QImage(g["w"], g["h"], QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(0)
        p = QPainter(img)
        draw(p, 0, 0, g, lines, look, st, kind, top_count=False)
        p.end()
        return img

    if times[0] > 0.0005:
        save(panel([]), "h0.png")
        marks.append((0.0, "h0.png"))
    for i, t in enumerate(times):
        if t > length:
            break
        name = f"h{i + 1}.png"
        save(panel(padlog.rows(evs, times, t, g["lines"], speed)), name)
        marks.append((t, name))
    panels = _concat(folder, "p.txt", marks, length)
    out = {"panels": panels, "counts": "", "x": g["x"], "y": g["y"]}
    if st.counts:
        cx, cy, cw, ch = count_cell(g)
        made: set[int] = set()

        def number(n: int) -> str:
            name = f"n{n}.png"
            if n not in made:
                img = QImage(cw, ch, QImage.Format.Format_ARGB32_Premultiplied)
                img.fill(0)
                if n:
                    p = QPainter(img)
                    draw_count(p, cw, ch, n, look, g["row"])
                    p.end()
                save(img, name)
                made.add(n)
            return name
        frame = 1.0 / (padlog.FPS * speed)          # a game frame, in the saved video's seconds
        ticks: list[tuple[float, str]] = []
        if times[0] > 0.0005:
            ticks.append((0.0, number(0)))
        for i, t in enumerate(times):
            if t > length:
                break
            end = min(length, times[i + 1] if i + 1 < len(times) else length)
            for k in range(1, padlog.MAX_COUNT + 1):
                at = t + (k - 1) * frame
                if at >= end - 1e-6:
                    break
                ticks.append((at, number(k)))
        out["counts"] = _concat(folder, "c.txt", ticks, length)
        out["cx"], out["cy"] = out["x"] + cx, out["y"] + cy
    return out


def _concat(folder: str, name: str, marks: list[tuple[float, str]], length: float) -> str:
    """An FFmpeg concat list: each picture from its time to the next one's (the last to the end); pictures shown for
    under half a millisecond are left out. A picture file's own time steps are 1/25 s, which would put each one on
    the nearest 25th of a second: each is opened with 10,000 steps a second instead (which FFmpeg only takes with
    its safe mode off: the list only names plain files written here, beside it). Each comes 0.6 ms early, so one
    due on a frame's time is on that frame whichever way the steps round."""
    keep: list[tuple[float, str]] = []
    for t, f in marks:
        t = max(0.0, min(length, t - 0.0006 if t > 0.0006 else 0.0))
        if keep and t - keep[-1][0] < 0.0005:
            keep[-1] = (keep[-1][0], f)
            continue
        keep.append((t, f))
    lines = ["ffconcat version 1.0"]
    for i, (t, f) in enumerate(keep):
        nxt = keep[i + 1][0] if i + 1 < len(keep) else max(length, t + 0.001)
        lines += [f"file {f}", "option framerate 10000", f"duration {nxt - t:.6f}"]
    # the last one stays to the end: the overlay keeps a list's last picture once it's over
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


# ---------------------------------------------------------------- live, over the game

class LiveView(QWidget):
    """The history as it's played, at the side of a screen: never takes the mouse or keyboard, never in a capture
    (as the frame-rate counter), so it isn't in the clips twice."""

    def __init__(self, log, settings):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint |
                         Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.log, self.s = log, settings
        self.look = Look(settings)
        self.events: list[tuple[float, int, int]] = []
        self.times: list[float] = []
        self.dev = -1
        self.kind = "xinput"
        self._tick = QTimer(self, interval=16, timeout=self.update)     # the newest number counts up
        log.live.connect(self._changed)
        settings.changed.connect(self._setting)
        self._style()

    def _setting(self, k: str):
        if k in ("inputs_set", "inputs_looks"):
            self.look = Look(self.s)
            self.update()
        elif k.startswith("inputs_live_") or k == "inputs_notation":
            self._style()

    def _style(self):
        self.st = Style(self.s["inputs_live_side"], self.s["inputs_live_size"], int(self.s["inputs_live_lines"]), True,
                        self.s["inputs_notation"])
        self.place()

    def place(self):
        scr = QGuiApplication.primaryScreen()
        if scr is None:
            return
        r = scr.geometry()
        self.g = geometry(r.width(), r.height(), self.st)
        self.setGeometry(r.left() + self.g["x"], r.top() + self.g["y"], self.g["w"], self.g["h"])
        self.update()

    def showEvent(self, e):
        super().showEvent(e)
        try:
            from .overlay import WDA_EXCLUDEFROMCAPTURE
            ctypes.windll.user32.SetWindowDisplayAffinity(int(self.winId()), WDA_EXCLUDEFROMCAPTURE)
        except (OSError, AttributeError, ImportError):
            pass
        self.log.watch(True)

    def hideEvent(self, e):
        super().hideEvent(e)
        self.log.watch(False)
        self._tick.stop()

    def _changed(self):
        import time
        since = time.perf_counter() - 30
        got = self.log.recent(since)
        if not got:
            return
        last = got[-1][1]                       # the controller pressed last
        self.dev = last
        self.kind = (self.log.devices.get(last) or {}).get("kind") or ("xinput" if last < 16 else "hid")
        self.events = [(t, di, b) for t, d, di, b in got if d == last]
        self.times = [t for t, _di, _b in self.events]
        self._tick.start()
        self.update()

    def paintEvent(self, e):
        import time
        p = QPainter(self)
        now = time.perf_counter()
        lines = padlog.rows(self.events, self.times, now, self.g["lines"]) if self.events else []
        draw(p, 0, 0, self.g, lines, self.look, self.st, self.kind)
        p.end()
        if not lines or lines[0][2] >= padlog.MAX_COUNT:
            self._tick.stop()                   # nothing counting up: no more repaints until the next change


# ---------------------------------------------------------------- pictures of your own

def _stored(img: QImage, key: str) -> str:
    """A picture copied in for a button, as a PNG at most PICTURE_PX tall; its file name."""
    if img.height() > PICTURE_PX:
        img = img.scaledToHeight(PICTURE_PX, Qt.TransformationMode.SmoothTransformation)
    d = pictures_dir()
    d.mkdir(parents=True, exist_ok=True)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    data = bytes(buf.data())
    import hashlib
    name = f"{re.sub(r'[^A-Za-z0-9]', '_', key)}-{hashlib.sha1(data).hexdigest()[:10]}.png"
    if not (d / name).exists():
        (d / name).write_bytes(data)
    return name


def load_picture(path: str) -> QImage | None:
    """A picture file (PNG, SVG, JPG, WebP…), see-through parts kept; None if it can't be read."""
    r = QImageReader(path)
    r.setAutoTransform(True)
    if path.lower().endswith(".svg"):
        r.setScaledSize(r.size().scaled(PICTURE_PX * 4, PICTURE_PX, Qt.AspectRatioMode.KeepAspectRatio))
    img = r.read()
    if img.isNull() or img.width() > 8192 or img.height() > 8192:
        return None
    return img.convertToFormat(QImage.Format.Format_ARGB32)


def set_picture(settings, key: str, path: str) -> bool:
    img = load_picture(path)
    if img is None:
        return False
    looks = dict(settings["inputs_looks"])
    looks[key] = {"picture": _stored(img, key)}
    settings.set("inputs_looks", looks)
    _forget_unused(looks)
    return True


def set_words(settings, key: str, words: str):
    looks = dict(settings["inputs_looks"])
    words = words.strip()[:6]
    if words:
        looks[key] = {"text": words}
    else:
        looks.pop(key, None)
    settings.set("inputs_looks", looks)
    _forget_unused(looks)


def reset(settings, key: str | None = None):
    """A button's own look back (None: every button's)."""
    looks = {} if key is None else {k: v for k, v in dict(settings["inputs_looks"]).items() if k != key}
    settings.set("inputs_looks", looks)
    _forget_unused(looks)


def _forget_unused(looks: dict):
    """Copies no button uses any more go (Hindsight's own copies: the originals stay where they were)."""
    used = {Path(str(v.get("picture"))).name for v in looks.values() if isinstance(v, dict) and v.get("picture")}
    d = pictures_dir()
    try:
        files = [e for e in os.scandir(d) if e.is_file() and e.name.lower().endswith(".png")]
    except OSError:
        return
    for e in files:
        if e.name not in used:
            try:
                os.remove(e.path)
            except OSError:
                pass


_NAME_KEYS = {k.lower(): k for k in [*padlog.XBOX, *DIRECTIONS]}


def _key_for(stem: str) -> str | None:
    s = stem.strip().lower()
    if s in _NAME_KEYS:
        return _NAME_KEYS[s]
    m = re.fullmatch(r"(?:#|button[ _-]?)?(\d{1,2})", s)
    if m and 1 <= int(m.group(1)) <= HID_MAX:
        return f"#{int(m.group(1))}"
    return None


def import_set(settings, path: str) -> tuple[int, list[str]]:
    """A set from a folder or a .zip: files named after the buttons (A.png, LT.svg, Up.png, 1.png for a stick's
    button 1), and words from a looks.json if there is one. Returns (how many buttons took a look, files not used)."""
    looks = dict(settings["inputs_looks"])
    found, skipped = 0, []
    items: list[tuple[str, bytes]] = []
    words: dict = {}
    try:
        if os.path.isdir(path):
            for e in sorted(os.scandir(path), key=lambda e: e.name.lower()):
                if not e.is_file() or e.stat().st_size > 8 * 1024 * 1024:
                    continue
                if e.name.lower() == "looks.json":
                    words = json.loads(Path(e.path).read_text(encoding="utf-8"))
                elif e.name.lower().endswith(PICTURE_TYPES):
                    items.append((e.name, Path(e.path).read_bytes()))
        else:
            with zipfile.ZipFile(path) as z:
                for info in z.infolist():
                    base = os.path.basename(info.filename)
                    if info.is_dir() or not base or info.file_size > 8 * 1024 * 1024:
                        continue
                    if base.lower() == "looks.json":
                        words = json.loads(z.read(info).decode("utf-8"))
                    elif base.lower().endswith(PICTURE_TYPES):
                        items.append((base, z.read(info)))
    except (OSError, ValueError, zipfile.BadZipFile, UnicodeDecodeError):
        return 0, []
    for name, data in items:
        key = _key_for(os.path.splitext(name)[0])
        img = QImage()
        if key is None or not img.loadFromData(data):
            skipped.append(name)
            continue
        if img.width() > 8192 or img.height() > 8192:
            skipped.append(name)
            continue
        looks[key] = {"picture": _stored(img.convertToFormat(QImage.Format.Format_ARGB32), key)}
        found += 1
    if isinstance(words, dict):
        if words.get("set") in {k for k, _ in SETS}:
            settings.set("inputs_set", words["set"])
        for k, v in (words.get("words") or {}).items():
            key = _key_for(str(k))
            if key and isinstance(v, str) and v.strip() and key not in {_key_for(os.path.splitext(n)[0]) for n, _ in items}:
                looks[key] = {"text": v.strip()[:6]}
                found += 1
    settings.set("inputs_looks", looks)
    _forget_unused(looks)
    return found, skipped


def export_set(settings, path: str) -> bool:
    """The set as a .zip to share: each picture named after its button, the words and the set in looks.json."""
    looks = dict(settings["inputs_looks"])
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            words = {}
            for key, v in looks.items():
                if not isinstance(v, dict):
                    continue
                if v.get("picture"):
                    f = pictures_dir() / Path(str(v["picture"])).name
                    if f.exists():
                        z.write(f, ("button " + key[1:] if key.startswith("#") else key) + ".png")
                elif v.get("text"):
                    words[key] = v["text"]
            z.writestr("looks.json", json.dumps({"set": settings["inputs_set"], "words": words}, indent=1))
        return True
    except OSError:
        return False


def preview(look: Look, key: str, px: int) -> QImage:
    """A button as the history shows it, px tall (for Settings)."""
    img = QImage(int(px * 1.8), px, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    look.draw_button(p, QRectF(0, 0, img.width(), px), key)
    p.end()
    return img

