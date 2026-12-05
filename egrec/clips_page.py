"""Clips: everything saved, as cards to find, star, rename, copy and delete (with Undo); and the editor that plays one,
trims it on a timeline of pictures and sound, and saves the part in the way that suits where it's going."""
from __future__ import annotations

import math
import os
import subprocess
import threading
import time
from pathlib import Path

from dataclasses import replace as _replace

from PySide6.QtCore import QFileInfo, QMimeData, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog,
                               QFileIconProvider, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QProgressBar, QScrollArea,
                               QSlider, QSpinBox, QStackedWidget, QStyle, QStyledItemDelegate, QToolButton, QVBoxLayout,
                               QWidget)

from . import edits
from . import eg_theme as theme
from . import exporter, hotkeys, look
from .editor_extras import LABEL_W, EditorExtras
from .editor_tools import TrackShape, hatch
from .hotkeys import Bindings
from .engine import size_text
from .widgets import EmptyState, LevelMeter, Segmented, ToggleSwitch, accent_button, button, hline

MIXED, SYSTEM, MIC = "PC sound and microphone", "PC sound", "Microphone"     # the track names a recording gets
MIC2, VOICES = "Microphone 2", "Microphones"         # a second microphone; the two together, without PC sound
CARD = "Capture card"                                  # a console's sound through a capture card


KIND_GLYPH = {"clip": "replay", "recording": "video", "screenshot": "camera", "audio": "mic", "export": "film"}
KIND_NAME = {"clip": "Clip", "recording": "Recording", "screenshot": "Screenshot", "audio": "Sound",
             "export": "Saved part"}


def kind_name(item) -> str:
    """What a file is, in a word: a sound file in the Microphone folder is a take of the microphone test."""
    if item.kind == "audio" and os.path.basename(os.path.dirname(item.path)) == "Microphone":
        return "Microphone take"
    return KIND_NAME.get(item.kind, "Clip")


FILTERS = [("All", None), ("Clips", {"clip", "export"}), ("Recordings", {"recording"}), ("Screenshots", {"screenshot"}),
           ("Sound", {"audio"})]
BAD_CHARS = set('\\/:*?"<>|')


def clock(t: float, tenths: bool = True) -> str:
    t = max(0.0, t)
    m, s = divmod(t, 60)
    h, m = divmod(int(m), 60)
    sec = f"{s:04.1f}" if tenths else f"{int(s):02d}"
    return f"{h}:{m:02d}:{sec}" if h else f"{m}:{sec}"


def show_in_folder(path: str):
    subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])


def copy_file(paths: list[str]):
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(p) for p in paths])
    QApplication.clipboard().setMimeData(md)


# ---------------------------------------------------------------- the cards

class CardDelegate(QStyledItemDelegate):
    """A card: the picture (16:9, rounded), its length, a star; the name and when below."""

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.cache: dict[str, QPixmap] = {}

    def sizeHint(self, option, index):
        return self.view.gridSize() - QSize(2, 2)

    def _thumb(self, item) -> QPixmap | None:
        key = item.thumb
        if not key:
            return None
        pm = self.cache.get(key)
        if pm is None:
            pm = QPixmap(key)
            if pm.isNull():
                return None
            self.cache[key] = pm
        return pm

    def paint(self, p: QPainter, option, index):
        item = index.data(Qt.ItemDataRole.UserRole)
        if item is None:
            return
        k = theme.tokens()
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(option.rect).adjusted(6, 6, -6, -6)
        sel = bool(option.state & QStyle.StateFlag.State_Selected)
        hov = bool(option.state & QStyle.StateFlag.State_MouseOver)
        bg = k.accentSoft if sel else (k.raised if hov else k.panel)
        if sel:
            bg = theme.blend(k.panel, k.accent, .14)
        p.setPen(QPen(k.accent if sel else (k.border if hov else k.line), 1.5 if sel else 1))
        p.setBrush(bg)
        p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), 10, 10)
        # the picture
        th = r.width() * 9 / 16
        tr = QRectF(r.left() + 6, r.top() + 6, r.width() - 12, th - 12 * 9 / 16)
        path = QPainterPath()
        path.addRoundedRect(tr, 7, 7)
        p.setClipPath(path)
        p.fillRect(tr, k.field if item.kind == "audio" else QColor("#0c0c0e"))
        pm = self._thumb(item)
        if pm is not None:
            s = max(tr.width() / pm.width(), tr.height() / pm.height())
            if item.kind == "audio":
                s = min(tr.width() / pm.width(), tr.height() / pm.height())
            w, h = pm.width() * s, pm.height() * s
            p.drawPixmap(QRectF(tr.center().x() - w / 2, tr.center().y() - h / 2, w, h), pm, QRectF(pm.rect()))
        else:
            theme.paint_icon(p, QRectF(tr.center().x() - 14, tr.center().y() - 14, 28, 28), KIND_GLYPH.get(item.kind, "film"),
                             k.text3)
        p.setClipping(False)
        # kind and length on the picture
        cap = look.tabular("Caption")
        p.setFont(cap)
        fm = QFontMetrics(cap)
        text = item.length_text()
        if text:
            tw = fm.horizontalAdvance(text) + 12
            br = QRectF(tr.right() - tw - 6, tr.bottom() - 22, tw, 18)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 170))
            p.drawRoundedRect(br, 5, 5)
            p.setPen(QColor("white"))
            p.drawText(br, int(Qt.AlignmentFlag.AlignCenter), text)
        kr = QRectF(tr.left() + 6, tr.top() + 6, 22, 22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 150))
        p.drawRoundedRect(kr, 6, 6)
        theme.paint_icon(p, kr.adjusted(4, 4, -4, -4), KIND_GLYPH.get(item.kind, "film"), QColor("white"))
        if item.starred:
            sr = QRectF(tr.right() - 28, tr.top() + 6, 22, 22)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawRoundedRect(sr, 6, 6)
            theme.paint_icon(p, sr.adjusted(4, 4, -4, -4), "star_fill", k.accent)
        # the words
        y = tr.bottom() + 10
        f = theme.font("Strong")
        p.setFont(f)
        p.setPen(k.text)
        title = QFontMetrics(f).elidedText(item.title, Qt.TextElideMode.ElideRight, int(r.width() - 20))
        p.drawText(QRectF(r.left() + 10, y, r.width() - 20, 18), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), title)
        p.setFont(theme.font("Caption"))
        p.setPen(k.text2)
        sub = f"{item.when_text()}  ·  {size_text(item.size)}"
        p.drawText(QRectF(r.left() + 10, y + 20, r.width() - 20, 16),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), sub)
        p.restore()


class CardGrid(QListWidget):
    opened = Signal(str)

    MIN_W = 236

    def __init__(self):
        super().__init__()
        self.setObjectName("clipList")
        self.setViewMode(QListWidget.ViewMode.IconMode)
        self.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.setMovement(QListWidget.Movement.Static)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSpacing(0)
        self.setWordWrap(False)
        self.setDragEnabled(False)
        self.delegate = CardDelegate(self)
        self.setItemDelegate(self.delegate)
        self.itemActivated.connect(lambda it: self.opened.emit(it.data(Qt.ItemDataRole.UserRole).path))
        self.setGridSize(QSize(self.MIN_W, int(self.MIN_W * 9 / 16) + 56))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        w = self.viewport().width() - 2
        cols = max(1, w // self.MIN_W)
        cw = w // cols
        size = QSize(cw, int((cw - 12) * 9 / 16) + 62)
        if size != self.gridSize():
            self.setGridSize(size)

    def paths(self) -> list[str]:
        return [it.data(Qt.ItemDataRole.UserRole).path for it in self.selectedItems()]


# ---------------------------------------------------------------- rename

class RenameDialog(QDialog):
    def __init__(self, parent, path: str):
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowCloseButtonHint)
        self.setWindowTitle("Rename")
        self.path = Path(path)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(theme.label("Name", "Strong"))
        self.edit = QLineEdit(self.path.stem)
        self.edit.selectAll()
        self.edit.setMinimumWidth(360)
        lay.addWidget(self.edit)
        self.error = theme.label("", "Caption")
        self.error.setProperty("role", "bad")
        self.error.hide()
        lay.addWidget(self.error)
        row = QHBoxLayout()
        row.addStretch(1)
        self.ok = accent_button("Rename")
        cancel = button("Cancel")
        row.addWidget(self.ok)
        row.addWidget(cancel)
        lay.addSpacing(6)
        lay.addLayout(row)
        self.ok.clicked.connect(self._check)
        cancel.clicked.connect(self.reject)
        self.edit.textChanged.connect(lambda: self.error.hide())
        self.new_path = ""

    def showEvent(self, e):
        super().showEvent(e)
        theme.set_caption_colour(self)

    def _check(self):
        name = self.edit.text().strip().rstrip(".")
        bad = sorted(BAD_CHARS & set(name))
        if not name:
            msg = "Type a name."
        elif bad:
            msg = "A name can't contain " + " ".join(bad)
        else:
            new = self.path.with_name(name + self.path.suffix)
            if new == self.path:
                self.reject()
                return
            if new.exists() and new.resolve() != self.path.resolve():
                msg = "There's already a file with that name here."
            else:
                self.new_path = str(new)
                self.accept()
                return
        self.error.setText(msg)
        self.error.show()


# ---------------------------------------------------------------- the timeline

class Timeline(QWidget):
    """Time ruler, a strip of pictures, the sound's shape, the part to keep between two handles, markers, the playhead."""
    seek = Signal(float)
    rangeChanged = Signal(float, float)
    partsChanged = Signal()

    L, R, RULER, STRIP, WAVE = 18, 18, 20, 56, 30

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(self.RULER + self.STRIP + self.WAVE + 18)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.duration = 0.0
        self.pos = 0.0
        self.a, self.b = 0.0, 0.0
        self.strip: QPixmap | None = None
        self.strip_cols, self.strip_n, self.strip_each = 0, 0, 1.0
        self.wave: list[float] = []
        self.wave_rate = 100
        self.markers: list[float] = []
        self.drag: str | None = None
        self.hover_x: float | None = None
        self.picture = True
        self.splits: list[float] = []           # where the clip is split into parts
        self.dropped: set[int] = set()          # the parts left out (by number, from 0)
        theme.notifier.changed.connect(self.update)

    def reset(self, duration: float, markers: list[float], picture: bool = True):
        self.duration = max(0.0, duration)
        self.pos = 0.0
        self.a, self.b = 0.0, self.duration
        self.strip, self.wave = None, []
        self.markers = markers
        self.picture = picture
        self.splits, self.dropped = [], set()
        self.update()

    # parts
    def segments(self) -> list[tuple[float, float, bool]]:
        """The clip's parts between the splits: (start, end, left out)."""
        edges = [0.0] + self.splits + [self.duration]
        return [(edges[i], edges[i + 1], i in self.dropped) for i in range(len(edges) - 1)]

    def seg_at(self, t: float) -> int:
        """The part a moment is in (at a split: the one starting there)."""
        return sum(1 for s in self.splits if t >= s - 1e-4)

    def split_at(self, t: float) -> bool:
        if not self.duration or t <= 0.1 or t >= self.duration - 0.1 or any(abs(t - s) < 0.1 for s in self.splits):
            return False
        i = self.seg_at(t)
        self.splits = sorted(self.splits + [t])
        self.dropped = {j + 1 if j > i else j for j in self.dropped} | ({i + 1} if i in self.dropped else set())
        self.update()
        self.partsChanged.emit()
        return True

    def toggle_drop(self, i: int) -> str:
        """Leaves a part out, or keeps it again; why not, if it can't be."""
        segs = self.segments()
        if not 0 <= i < len(segs) or len(segs) < 2:
            return "Split the clip first: each part can then be left out."
        if i in self.dropped:
            self.dropped.discard(i)
        else:
            left = [j for j, (a, b, d) in enumerate(segs)
                    if j != i and not d and min(b, self.b) - max(a, self.a) > 0.05]
            if not left:
                return "One part at least has to stay."
            self.dropped.add(i)
        self.update()
        self.partsChanged.emit()
        return ""

    def join_parts(self):
        self.splits, self.dropped = [], set()
        self.update()
        self.partsChanged.emit()

    def kept_parts(self) -> list[tuple[float, float]]:
        """For the save: the parts kept, [] when none is left out."""
        if not self.dropped:
            return []
        return [(a, b) for a, b, d in self.segments() if not d]

    def kept_seconds(self) -> float:
        return edits.kept_seconds(edits.kept(self.a, self.b, self.kept_parts()))

    def skip_from(self, t: float) -> float | None:
        """Playing: where a part left out ends (None when t is in a part kept)."""
        if not self.dropped:
            return None
        segs = self.segments()
        i = self.seg_at(t)
        if i not in self.dropped:
            return None
        while i in self.dropped and i < len(segs) - 1:
            i += 1
        return self.duration if i in self.dropped else segs[i][0]

    def set_duration(self, d: float):
        if d > 0 and abs(d - self.duration) > 0.01:
            full = self.b >= self.duration - 0.01 or self.b == 0
            self.duration = d
            if full:
                self.b = d
            self.b = min(self.b, d)
            self.update()

    def set_pos(self, t: float):
        self.pos = t
        self.update()

    def set_range(self, a: float, b: float, emit: bool = True):
        a, b = max(0.0, min(a, self.duration)), max(0.0, min(b, self.duration))
        if b - a < 0.1:
            return
        self.a, self.b = a, b
        self.update()
        if emit:
            self.rangeChanged.emit(a, b)

    # geometry
    def _w(self) -> float:
        return max(1.0, self.width() - self.L - self.R)

    def x(self, t: float) -> float:
        return self.L + (t / self.duration if self.duration else 0) * self._w()

    def t(self, x: float) -> float:
        return max(0.0, min(self.duration, (x - self.L) / self._w() * self.duration)) if self.duration else 0.0

    def _band(self) -> QRectF:
        top = self.RULER + 4
        h = (self.STRIP if self.picture else 0) + self.WAVE + (0 if self.picture else 26)
        return QRectF(self.L, top, self._w(), h)

    # mouse
    def _hit(self, x: float) -> str:
        if abs(x - self.x(self.a)) <= 9:
            return "a"
        if abs(x - self.x(self.b)) <= 9:
            return "b"
        for i, s in enumerate(self.splits):
            if abs(x - self.x(s)) <= 5:
                return f"s{i}"
        return "pos"

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or not self.duration:
            return
        x = e.position().x()
        self.drag = self._hit(x)
        self._apply(x)

    def mouseMoveEvent(self, e):
        x = e.position().x()
        self.hover_x = x
        if self.drag:
            self._apply(x)
        else:
            h = self._hit(x) if self.duration else "pos"
            self.setCursor(Qt.CursorShape.SizeHorCursor if h in ("a", "b") else Qt.CursorShape.SplitHCursor
                           if h.startswith("s") else Qt.CursorShape.PointingHandCursor)
        self.update()

    def mouseReleaseEvent(self, e):
        self.drag = None

    def leaveEvent(self, e):
        self.hover_x = None
        self.update()

    def _apply(self, x: float):
        t = self.t(x)
        if self.drag == "a":
            self.set_range(min(t, self.b - 0.1), self.b)
            self.seek.emit(self.a)
        elif self.drag == "b":
            self.set_range(self.a, max(t, self.a + 0.1))
            self.seek.emit(self.b)
        elif self.drag and self.drag.startswith("s"):         # a split moved, between its neighbours
            i = int(self.drag[1:])
            lo = self.splits[i - 1] + 0.1 if i > 0 else 0.1
            hi = self.splits[i + 1] - 0.1 if i + 1 < len(self.splits) else self.duration - 0.1
            self.splits[i] = max(lo, min(hi, t))
            self.pos = self.splits[i]
            self.seek.emit(self.splits[i])
            self.partsChanged.emit()
        else:
            self.pos = t
            self.seek.emit(t)
        self.update()

    # drawing
    def _step(self) -> float:
        for s in (0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600):
            if s / max(self.duration, 0.001) * self._w() >= 64:
                return s
        return 3600

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        band = self._band()
        # ruler
        cap = theme.font("Caption")
        cap.setPixelSize(10)
        p.setFont(cap)
        if self.duration:
            step = self._step()
            t = 0.0
            while t <= self.duration + 1e-6:
                x = self.x(t)
                p.setPen(QPen(k.text3, 1))
                p.drawLine(QPointF(x, self.RULER - 4), QPointF(x, self.RULER))
                p.drawText(QRectF(x - 30, 0, 60, self.RULER - 5), int(Qt.AlignmentFlag.AlignCenter), clock(t, step < 1))
                half = x + step / 2 / self.duration * self._w()
                if half < self.L + self._w():
                    p.drawLine(QPointF(half, self.RULER - 2), QPointF(half, self.RULER))
                t += step
        # the strip and the sound
        path = QPainterPath()
        path.addRoundedRect(band, 6, 6)
        p.save()
        p.setClipPath(path)
        p.fillRect(band, k.field)
        if self.picture and self.strip is not None and self.strip_n and self.duration:
            tile_w = self.strip.width() / max(1, self.strip_cols)
            sr = QRectF(band.left(), band.top(), band.width(), self.STRIP)
            x = sr.left()
            want_w = self.STRIP * tile_w / self.strip.height()      # each picture at its own shape
            while x < sr.right():
                tt = self.t(x + want_w / 2)
                i = min(self.strip_n - 1, int(tt / self.strip_each))
                p.drawPixmap(QRectF(x, sr.top(), want_w, self.STRIP), self.strip,
                             QRectF(i * tile_w, 0, tile_w, self.strip.height()))
                x += want_w
        wave_top = band.top() + (self.STRIP if self.picture else 0)
        wave_h = band.bottom() - wave_top
        if self.wave and self.duration:
            mid = wave_top + wave_h / 2
            n = len(self.wave)
            cols = int(band.width())
            p.setPen(Qt.PenStyle.NoPen)
            for cx in range(0, cols, 2):
                t0 = cx / cols * self.duration
                t1 = (cx + 2) / cols * self.duration
                i0, i1 = int(t0 * self.wave_rate), max(int(t0 * self.wave_rate) + 1, int(t1 * self.wave_rate))
                v = max(self.wave[min(i0, n - 1):min(i1, n)] or [0.0])
                v = v ** 0.6                         # quiet sound still shows
                h = max(1.0, v * (wave_h - 6))
                inside = self.a <= t0 <= self.b and not (self.dropped and self.seg_at(t0) in self.dropped)
                p.setBrush(theme.alpha(k.accent, .85) if inside else k.text3)
                p.drawRect(QRectF(band.left() + cx, mid - h / 2, 1.4, h))
        elif not self.wave:
            p.setPen(QPen(k.line, 1))
            p.drawLine(QPointF(band.left(), wave_top + wave_h / 2), QPointF(band.right(), wave_top + wave_h / 2))
        # outside the part: dimmed
        shade = QColor(0, 0, 0, 150) if k.dark else QColor(255, 255, 255, 170)
        if self.duration:
            xa, xb = self.x(self.a), self.x(self.b)
            p.fillRect(QRectF(band.left(), band.top(), xa - band.left(), band.height()), shade)
            p.fillRect(QRectF(xb, band.top(), band.right() - xb, band.height()), shade)
            for a, b, d in (self.segments() if self.dropped else []):          # parts left out: shaded and struck
                if d:
                    r = QRectF(self.x(a), band.top(), self.x(b) - self.x(a), band.height())
                    p.fillRect(r, shade)
                    hatch(p, r, theme.alpha(k.text2, .35), 8)
                    if r.width() > 76:
                        lab = QRectF(r.center().x() - 36, band.top() + band.height() / 2 - 10, 72, 20)
                        p.setPen(Qt.PenStyle.NoPen)
                        p.setBrush(theme.alpha(k.raised, .92))
                        p.drawRoundedRect(lab, 5, 5)
                        p.setPen(QPen(k.text2, 1))
                        p.drawText(lab, int(Qt.AlignmentFlag.AlignCenter), "Left out")
        p.restore()
        p.setPen(QPen(k.line, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(band.adjusted(.5, .5, -.5, -.5), 6, 6)
        if not self.duration:
            return
        # the part: a frame and two handles
        xa, xb = self.x(self.a), self.x(self.b)
        p.setPen(QPen(k.accent, 2))
        p.drawRoundedRect(QRectF(xa, band.top() - 1, xb - xa, band.height() + 2), 5, 5)
        for x, left in ((xa, True), (xb, False)):
            hr = QRectF(x - (10 if left else 0), band.top() - 1, 10, band.height() + 2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(k.accent)
            p.drawRoundedRect(hr, 4, 4)
            p.setPen(QPen(k.onAccent, 1.2))
            c = hr.center()
            p.drawLine(QPointF(c.x() - 1.5, c.y() - 7), QPointF(c.x() - 1.5, c.y() + 7))
            p.drawLine(QPointF(c.x() + 1.5, c.y() - 7), QPointF(c.x() + 1.5, c.y() + 7))
        # the splits, and under the band the part the playhead is in (what Leave out and a track's part act on)
        if self.splits:
            segs = self.segments()
            i = self.seg_at(self.pos)
            a, b, _d = segs[min(i, len(segs) - 1)]
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.alpha(k.accent, .75))
            p.drawRoundedRect(QRectF(self.x(a) + 1, band.bottom() + 4, max(2.0, self.x(b) - self.x(a) - 2), 3), 1.5, 1.5)
            for s in self.splits:
                x = self.x(s)
                p.setPen(QPen(k.window, 4))
                p.drawLine(QPointF(x, band.top()), QPointF(x, band.bottom()))
                p.setPen(QPen(k.text, 2))
                p.drawLine(QPointF(x, band.top()), QPointF(x, band.bottom()))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(k.text)
                notch = QPainterPath()
                notch.moveTo(x - 4.5, band.top() - 1)
                notch.lineTo(x + 4.5, band.top() - 1)
                notch.lineTo(x, band.top() + 5)
                notch.closeSubpath()
                p.drawPath(notch)
        # markers
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(k.info)
        for m in self.markers:
            x = self.x(m)
            tri = QPainterPath()
            tri.moveTo(x - 5, self.RULER - 1)
            tri.lineTo(x + 5, self.RULER - 1)
            tri.lineTo(x, self.RULER + 6)
            tri.closeSubpath()
            p.drawPath(tri)
        # pointer and playhead
        if self.hover_x is not None and not self.drag and band.left() <= self.hover_x <= band.right():
            p.setPen(QPen(theme.alpha(k.text, .35), 1))
            p.drawLine(QPointF(self.hover_x, band.top()), QPointF(self.hover_x, band.bottom()))
        x = self.x(self.pos)
        p.setPen(QPen(k.text, 2))
        p.drawLine(QPointF(x, self.RULER - 2), QPointF(x, band.bottom() + 3))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(k.text)
        p.drawEllipse(QPointF(x, self.RULER - 3), 4.5, 4.5)


# ---------------------------------------------------------------- choosing how to save

class OptionCard(QFrame):
    """A choice with a title and a line that explains it; the chosen one has the accent's edge."""
    picked = Signal(str)

    def __init__(self, key: str, title: str, text: str):
        super().__init__()
        self.key = key
        self.on = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(title)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 9, 12, 10)
        lay.setSpacing(2)
        self.title = theme.label(title, "Strong")
        self.text = theme.label(text, "Caption", "dim")
        self.text.setWordWrap(True)
        lay.addWidget(self.title)
        lay.addWidget(self.text)
        self.extra = QVBoxLayout()
        self.extra.setContentsMargins(0, 6, 0, 0)
        lay.addLayout(self.extra)
        theme.notifier.changed.connect(self._style)
        self._style()

    def set_on(self, on: bool):
        self.on = on
        self._style()

    def _style(self):
        k = theme.tokens()
        border = k.accent.name() if self.on else k.line.name()
        bg = theme.blend(k.panel, k.accent, .10) if self.on else k.panel
        self.setStyleSheet(f"OptionCard {{ background: {bg.name()}; border: 1px solid {border}; border-radius: 8px; }}")

    def mousePressEvent(self, e):
        self.picked.emit(self.key)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.picked.emit(self.key)
        else:
            super().keyPressEvent(e)


# ---------------------------------------------------------------- the editor

# ---------------------------------------------------------------- the clip's sound, track by track

def fx_text(fx: edits.TrackFx) -> str:
    """A track's changes in a few words: "strong noise removal, 120 ms later, 2 parts silenced"."""
    out = [edits.CLEAN_NAME.get(k, k).lower() for k in fx.clean]
    if fx.offset:
        out.append(f"{abs(fx.offset) * 1000:.0f} ms {'later' if fx.offset > 0 else 'earlier'}")
    silent = sum(1 for p in fx.parts if p[2] <= 0)
    other = len(fx.parts) - silent
    if silent:
        out.append(f"{silent} part{'s' if silent > 1 else ''} silenced")
    if other:
        out.append(f"{other} part{'s' if other > 1 else ''} turned up or down")
    text = ", ".join(out)
    return text[:1].upper() + text[1:]


def with_part(fx: edits.TrackFx, a: float, b: float, g: float) -> edits.TrackFx:
    """The track with a..b at volume g (1: as recorded), its other parts kept; parts side by side at one volume
    joined, so no ramp is heard between them."""
    out = []
    for pa, pb, pg in fx.parts:
        if pb <= a + 1e-3 or pa >= b - 1e-3:
            out.append((pa, pb, pg))
            continue
        if pa < a - 1e-3:
            out.append((pa, a, pg))
        if pb > b + 1e-3:
            out.append((b, pb, pg))
    if abs(g - 1.0) > 1e-6:
        out.append((a, b, g))
    joined: list[list] = []
    for pa, pb, pg in sorted(out):
        if joined and abs(joined[-1][1] - pa) < 1e-3 and abs(joined[-1][2] - pg) < 1e-6:
            joined[-1][1] = pb
        else:
            joined.append([pa, pb, pg])
    return edits.TrackFx(fx.offset, [tuple(x) for x in joined], list(fx.clean))


def part_gain(fx: edits.TrackFx, a: float, b: float) -> float:
    m = (a + b) / 2
    for pa, pb, g in fx.parts:
        if pa <= m <= pb:
            return g
    return 1.0


class TrackRow(QWidget):
    """One sound track in the clip editor, like a sound on the Capture page: how loud it is as the clip plays, its
    shape over the whole clip (with the parts changed), its volume, on or off, a button to hear it alone, and a menu of
    what can be changed in it: a part silenced or turned down, cleaned up, moved in time."""
    changed = Signal()
    soloed = Signal(object, bool)
    menuWanted = Signal(object)
    seek = Signal(float)
    NAME_W = 150

    def __init__(self, index: int, title: str, role: str, ic, indent: bool, on: bool = True, default_vol: int = 100):
        super().__init__()
        self.index, self.title, self.role, self.default_on = index, title, role, on
        self.default_vol = default_vol
        self.fx = edits.TrackFx()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(30 if indent else 0, 0, 0, 0)
        lay.setSpacing(10)
        icon = QLabel()
        icon.setFixedSize(16, 16)
        icon.setPixmap(ic.pixmap(16, 16))
        self.name = theme.label("", "Body")
        name_w = self.NAME_W - (30 if indent else 0)     # the meters all start in one line
        self.name.setFixedWidth(name_w)
        self.name.setText(self.name.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, name_w))
        self.name.setToolTip(title)
        self.meter = LevelMeter(channels=2, compact=True)
        self.meter.setFixedWidth(110)
        self.meter.setAccessibleName(f"{title} level")
        self.meter.setToolTip(f"How loud {title} is as the clip plays, at the volume chosen")
        self.shape = TrackShape(title)
        self.shape.seek.connect(self.seek)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 200)
        self.volume.setValue(default_vol)
        self.volume.setFixedWidth(90)
        self.volume.setAccessibleName(f"{title} volume")
        self.volume.setToolTip(f"{title}: as it was recorded at 100 %" if role != "music" else
                               "The music's volume: under a voice, 30 to 50 % is about right")
        self.pct = QLabel(f"{default_vol}%")
        self.pct.setFont(look.tabular("Caption"))
        self.pct.setProperty("role", "dim")
        self.pct.setFixedWidth(34)
        self.switch = ToggleSwitch(checked=on, name=f"{title} heard")
        self.switch.setToolTip(f"Off: {title} isn't heard, and isn't in what you hear when you save")
        self.solo = theme.icon_button("headphones", f"Hear {title} alone", 14, True)
        self.solo.setFixedSize(24, 24)
        self.more = theme.icon_button("more", "", 14)
        self.more.setFixedSize(24, 24)
        self.more.setAccessibleName(f"Change {title}")
        self.more.clicked.connect(lambda: self.menuWanted.emit(self))
        lay.addWidget(icon)
        lay.addWidget(self.name)
        lay.addWidget(self.meter)
        lay.addWidget(self.shape, 1)
        lay.addWidget(self.volume)
        lay.addWidget(self.pct)
        lay.addWidget(self.switch)
        lay.addWidget(self.solo)
        lay.addWidget(self.more)
        self.volume.valueChanged.connect(self._vol)
        self.switch.toggled.connect(self._on)
        self.solo.toggled.connect(lambda v: self.soloed.emit(self, v))
        self._shown_on(on)
        self.set_fx(self.fx, emit=False)

    @property
    def on(self) -> bool:
        return self.switch.isChecked()

    @property
    def gain(self) -> float:
        return self.volume.value() / 100.0

    def level_default(self) -> bool:
        return self.on == self.default_on and self.volume.value() == self.default_vol and not self.solo.isChecked()

    def is_default(self) -> bool:
        return self.level_default() and self.fx.is_default()

    def set_fx(self, fx: edits.TrackFx, emit: bool = True):
        self.fx = fx
        self.shape.set_parts(list(fx.parts))
        what = fx_text(fx)
        theme.set_button_icon(self.more, "more", "accent" if what else "auto")
        if self.role == "music":
            self.more.setToolTip("The music: where it starts, its fade, another song")
        else:
            self.more.setToolTip(f"Change {self.title}: a part silenced or turned down, cleaned up, moved in time"
                                 + (f"\nNow: {what}" if what else ""))
        if emit:
            self.changed.emit()

    def reset(self):
        for w in (self.volume, self.switch, self.solo):
            w.blockSignals(True)
        self.volume.setValue(self.default_vol)
        self.pct.setText(f"{self.default_vol}%")
        self.switch.setChecked(self.default_on)
        self.solo.setChecked(False)
        for w in (self.volume, self.switch, self.solo):
            w.blockSignals(False)
        self.set_fx(edits.TrackFx(), emit=False)
        self._shown_on(self.default_on)

    def _vol(self, v: int):
        self.pct.setText(f"{v}%")
        self.changed.emit()

    def _on(self, on: bool):
        self._shown_on(on)
        self.changed.emit()

    def _shown_on(self, on: bool):
        for w in (self.volume, self.pct):
            w.setEnabled(on)
        self.shape.set_off(not on)
        if not on:
            self.meter.clear()

    def show_level(self, lv, gain: float):
        """lv: (left peak, right peak, left RMS, right RMS) in dB, or None; gain: the volume it's heard at."""
        if lv is None or gain <= 0:
            if self.meter.active:
                self.meter.clear()
            return
        g = 20 * math.log10(gain)
        self.meter.set_levels((lv[0] + g, lv[1] + g), (lv[2] + g, lv[3] + g), max(lv[0], lv[1]) + g >= 0)


class TrackMixer(QWidget):
    """The clip's sound, like Sound on the Capture page: PC sound with the programs in it, and the microphone, each
    with a meter as the clip plays, its shape over the clip, its volume, on or off, a button to hear it alone and a
    menu of changes (a part silenced, clean-up, timing); and music under it. Turning a program up, down or off makes PC
    sound out of the programs' tracks, as recording does. What's heard is what "What you hear" saves."""
    changed = Signal()
    menuWanted = Signal(object)
    musicWanted = Signal()
    seek = Signal(float)

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        self.rows: list[TrackRow] = []
        self.levels: list[list] = []
        self.mixed: int | None = None           # the track with PC sound and the microphone together
        self.known = False                      # Hindsight's own tracks (PC sound, microphone, programs)
        self.n_tracks = 0
        self.music: edits.Music | None = None
        self.music_row: TrackRow | None = None
        self.music_levels: list = []
        self.part_start = 0.0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.head_btn = button("Sound", "ghost", "down")
        self.head_btn.setToolTip("Show or hide the sound tracks")
        self.head_btn.clicked.connect(self._fold)
        head.addWidget(self.head_btn)
        self.head_note = theme.label("Hear each track, turn it up, down or off; ⋯ for more.", "Caption", "dim")
        head.addWidget(self.head_note)
        head.addStretch(1)
        self.music_btn = button("Add music", "link", "music")
        self.music_btn.setToolTip("Music under the clip, at a volume you choose; it fades out at the end")
        self.music_btn.clicked.connect(self.musicWanted)
        head.addWidget(self.music_btn)
        self.reset_btn = button("Reset", "link")
        self.reset_btn.setToolTip("Every track back as it was recorded")
        self.reset_btn.clicked.connect(self.reset)
        head.addWidget(self.reset_btn)
        lay.addLayout(head)
        self.body = QWidget()
        bl = QVBoxLayout(self.body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(2)
        self.body_lay = bl
        lay.addWidget(self.body)
        self.note = theme.label("", "Caption", "hint")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self._show_folded()

    # building
    def _row(self, i: int, title: str, role: str, ic, indent: bool, on: bool = True, vol: int = 100) -> TrackRow:
        r = TrackRow(i, title, role, ic, indent, on, vol)
        r.changed.connect(self._changed)
        r.soloed.connect(self._solo)
        r.menuWanted.connect(self.menuWanted)
        r.seek.connect(self.seek)
        return r

    def load(self, item, titles: list | None = None):
        self.set_music(None, emit=False)
        while self.body_lay.count():
            w = self.body_lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self.rows, self.levels = [], []
        titles = list(titles if titles is not None else (item.tracks or [])) if item else []
        progs = list(getattr(item, "programs", []) or []) if item else []
        self.n_tracks = len(titles)
        self.known = any(t in (MIXED, SYSTEM, MIC, MIC2, CARD) for t in titles)
        self.mixed = titles.index(MIXED) if MIXED in titles and (SYSTEM in titles or MIC in titles) else None
        if self.mixed is None and VOICES in titles and MIC in titles and MIC2 in titles:
            self.mixed = titles.index(VOICES)
        dim = lambda name: theme.icon(name, "dim")          # noqa: E731

        def add(i: int, role: str, ic, indent: bool, on: bool = True):
            r = self._row(i, titles[i], role, ic, indent, on)
            self.rows.append(r)
            self.body_lay.addWidget(r)

        if self.known:
            others = [i for i, t in enumerate(titles) if t not in (MIXED, SYSTEM, MIC, MIC2, CARD) and i != self.mixed]
            if SYSTEM in titles:
                add(titles.index(SYSTEM), "system", dim("volume"), False)
            elif self.mixed is None and MIXED in titles:
                add(titles.index(MIXED), "mixed", dim("volume"), False)
            if CARD in titles:
                add(titles.index(CARD), "card", dim("game"), False)
            if others:
                cap = theme.label("Programs" if SYSTEM in titles else "Their own tracks", "Caption", "dim")
                cap.setContentsMargins(30, 2, 0, 0)
                self.body_lay.addWidget(cap)
            for i in others:
                add(i, "program", self._program_icon(titles[i], progs[i] if i < len(progs) else []), True)
            if MIC in titles:
                add(titles.index(MIC), "mic", dim("mic"), False)
            if MIC2 in titles:
                add(titles.index(MIC2), "mic2", dim("mic"), False)
        else:
            for i in range(len(titles)):                    # another program's file: players play the first track
                add(i, "other", dim("volume"), False, on=i == 0)
        self.setVisible(len(titles) >= 1)
        self._changed()

    @staticmethod
    def _program_icon(title: str, prog: list):
        if title == "Game":
            return theme.icon("game", "dim")
        for p in prog or []:
            path = p.get("path", "") if isinstance(p, dict) else ""
            if path and os.path.exists(path):
                ic = QFileIconProvider().icon(QFileInfo(path))
                if not ic.isNull():
                    return ic
        return theme.icon("apps", "dim")

    def _fold(self):
        self.s.set("editor_sound_open", not self.s["editor_sound_open"])
        self._show_folded()

    def _show_folded(self):
        open_ = bool(self.s["editor_sound_open"])
        self.body.setVisible(open_)
        self.head_note.setVisible(open_)
        theme.set_button_icon(self.head_btn, "down" if open_ else "right")
        self._note()

    # music
    def set_music(self, path: str | None, emit: bool = True):
        if self.music_row is not None:
            self.body_lay.removeWidget(self.music_row)
            self.music_row.deleteLater()
            self.music_row = None
        self.music, self.music_levels = None, []
        if path:
            self.music = edits.Music(path)
            self.music_row = self._row(-1, Path(path).stem, "music", theme.icon("music", "dim"), False, True, 50)
            self.music_row.shape.setToolTip(f"{Path(path).name}: where it's heard in the clip")
            self.body_lay.addWidget(self.music_row)
            self._music_shift()
        self.music_btn.setVisible(self.music is None)
        if emit:
            self._changed()

    def set_music_options(self, start: float | None = None, fade: bool | None = None):
        if self.music is None:
            return
        self.music = _replace(self.music, start=self.music.start if start is None else max(0.0, start),
                              fade=self.music.fade if fade is None else fade)
        self._music_shift()
        self._changed()

    def set_music_levels(self, levels: list):
        self.music_levels = levels or []
        if self.music_row is not None:
            self.music_row.shape.set_levels(self.music_levels, exporter.LEVEL_STEP)

    def _music_shift(self):
        if self.music_row is not None and self.music is not None:
            self.music_row.shape.set_shift(self.part_start + self.music.start)

    def music_gain(self) -> float:
        r = self.music_row
        if r is None or not r.on or any(x.solo.isChecked() for x in self.rows):
            return 0.0
        return r.gain

    def edit_music(self) -> edits.Music | None:
        g = self.music_gain()
        return _replace(self.music, gain=g) if self.music is not None and g > 0 else None

    # what's heard
    def _all_rows(self) -> list[TrackRow]:
        return self.rows + ([self.music_row] if self.music_row is not None else [])

    def _role(self, role: str) -> TrackRow | None:
        return next((r for r in self.rows if r.role == role), None)

    def _programs(self) -> list[TrackRow]:
        return [r for r in self.rows if r.role == "program"]

    def programs_changed(self) -> bool:
        return any(not r.on or r.volume.value() != 100 or not r.fx.is_default() for r in self._programs())

    def level_default(self) -> bool:
        """Every track on or off, and as loud, as recorded (changes inside a track aside)."""
        return all(r.level_default() for r in self.rows)

    def tracks_default(self) -> bool:
        return all(r.is_default() for r in self.rows)

    def is_default(self) -> bool:
        return self.tracks_default() and self.music is None

    def heard(self) -> list[tuple[int, float]]:
        """The tracks heard, each with its volume (1.0 as recorded)."""
        if self.music_row is not None and self.music_row.solo.isChecked():
            return []
        solo = [r for r in self.rows if r.solo.isChecked()]
        if solo:
            return [(r.index, r.gain) for r in solo if r.gain > 0]
        out = []
        if not self.known:
            out = [(r.index, r.gain) for r in self.rows if r.on]
        else:
            pc = self._role("system") or self._role("mixed")
            progs = self._programs()
            if pc is not None:
                if pc.on:
                    if pc.role == "system" and self.programs_changed():
                        out += [(r.index, r.gain * pc.gain) for r in progs if r.on]
                    else:
                        out.append((pc.index, pc.gain))
            else:
                out += [(r.index, r.gain) for r in progs if r.on]
            for role in ("card", "mic", "mic2"):
                mic = self._role(role)
                if mic is not None and mic.on:
                    out.append((mic.index, mic.gain))
        return [(i, g) for i, g in out if g > 0]

    def export_fx(self, combine: bool = True) -> dict:
        """Each track's changes, for the save. combine: PC sound made of the programs' tracks (they stand in for it)
        gives them PC sound's changes."""
        out = {r.index: r.fx for r in self.rows if not r.fx.is_default()}
        pc = self._role("system")
        if combine and pc is not None and not pc.fx.is_default() and self.programs_changed():
            for r in self._programs():
                out[r.index] = r.fx.combined(pc.fx)
        return out

    def sound_key(self) -> str:
        """What's heard in the exporter's words: "none", "t:2", or "mix:1@0.8,2"."""
        heard = self.heard()
        if not heard:
            return "none"
        made = [r for r in (self._role("system"), self._role("mic"), self._role("mic2"), self._role("card"))
                if r is not None]
        if self.mixed is not None and len(made) >= 2 and all(r.fx.is_default() for r in made) and \
                sorted(heard) == sorted((r.index, 1.0) for r in made):
            return f"t:{self.mixed}"
        if len(heard) == 1 and abs(heard[0][1] - 1.0) < 1e-6:
            return f"t:{heard[0][0]}"
        return "mix:" + ",".join(f"{i}@{g:.3f}" for i, g in heard)

    def playback(self, music_aid: int | None = None, end: float = 0.0) -> tuple[int | None, str]:
        """For the player: (mpv's audio id, or None for no sound; or a graph mixing the tracks heard, each with its
        changes, and the music)."""
        key = self.sound_key()
        srcs = [] if key == "none" else [(int(key[2:]), 1.0)] if key.startswith("t:") else self.heard()
        fx = self.export_fx(True)
        mg = self.music_gain() if music_aid is not None and self.music is not None else 0.0
        if not srcs and mg <= 0:
            return None, ""
        if len(srcs) == 1 and mg <= 0 and abs(srcs[0][1] - 1.0) < 1e-6 and srcs[0][0] not in fx:
            return srcs[0][0] + 1, ""
        chains = []
        for n, (i, g) in enumerate(srcs):
            f = edits.track_chain(fx.get(i), 0.0, preview=True)
            chains.append(f"[aid{i + 1}]{f + ',' if f else ''}volume={g:.4f}[m{n}]")
        if mg > 0:
            m = self.music
            d = self.part_start + m.start
            f = ["aresample=48000", "aformat=channel_layouts=stereo", f"volume={mg:.4f}"]
            if d > 0:
                f.append(f"adelay=delays={int(round(d * 1000))}:all=1")
            if end > d + 0.5:
                f.append(f"atrim=end={end:.3f}")
                if m.fade and end - d > 3:
                    f.append(f"afade=t=out:st={end - 2:.3f}:d=2")
            chains.append(f"[aid{music_aid}]{','.join(f)}[m{len(chains)}]")
        if len(chains) == 1:
            return None, chains[0].rsplit("[", 1)[0] + "[ao]"
        ins = "".join(f"[m{n}]" for n in range(len(chains)))
        return None, ";".join(chains) + f";{ins}amix=inputs={len(chains)}:normalize=0:dropout_transition=0[ao]"

    def describe(self) -> str:
        heard = self.heard()
        titles = {r.index: r.title for r in self.rows}
        text = exporter.mix_name([titles.get(i, f"Track {i + 1}") for i in range(max(titles) + 1)], heard) \
            if heard and titles else ""
        if self.music_gain() > 0:
            text = f"{text} and music" if text else "Music"
        return text

    # changes
    def _solo(self, row: TrackRow, on: bool):
        if on:
            for r in self._all_rows():
                if r is not row and r.solo.isChecked():
                    r.solo.blockSignals(True)
                    r.solo.setChecked(False)
                    r.solo.blockSignals(False)
        self._changed()

    def _changed(self):
        pc = self._role("system")
        if pc is not None:
            for r in self._programs():
                r.setEnabled(pc.on)         # as on the Capture page: no PC sound, none of the programs in it
        self.reset_btn.setVisible(bool(self.rows) and not self.tracks_default())
        self._note()
        self.changed.emit()

    def _note(self):
        text = ""
        pc = self._role("system")
        if self.s["editor_sound_open"] and pc and pc.on and self.programs_changed() and \
                not any(r.solo.isChecked() for r in self._all_rows()):
            text = ("While a program is turned up, down or off, PC sound is made of the programs' own tracks: "
                    "Windows' own sounds (notifications) and programs without a track are left out.")
        self.note.setText(text)
        self.note.setVisible(bool(text))

    def reset(self):
        for r in self._all_rows():
            r.reset()
        self._changed()

    # the clip's time: the shapes and the meters
    def set_levels(self, levels: list):
        self.levels = levels or []
        for r in self.rows:
            if 0 <= r.index < len(self.levels):
                r.shape.set_levels(self.levels[r.index], exporter.LEVEL_STEP)

    def set_span(self, duration: float, a: float, b: float, dropped: list[tuple[float, float]]):
        """The clip's length, the part to save and the parts left out, for every track's shape."""
        self.part_start = a
        for r in self._all_rows():
            r.shape.set_span(duration, a, b, dropped)
        self._music_shift()

    def show_at(self, t: float, playing: bool):
        heard = dict(self.heard()) if playing else {}
        k = int(t / exporter.LEVEL_STEP)
        pc = self._role("system")
        for r in self.rows:
            r.shape.set_pos(t)
            lv = None
            if playing and r.index < len(self.levels) and 0 <= k < len(self.levels[r.index]):
                lv = self.levels[r.index][k]
            if r.index in heard:
                g = heard[r.index]
            elif r.role == "program" and pc is not None and r.index not in heard and pc.index in heard and r.on:
                g = r.gain                  # in PC sound, as it was recorded
            else:
                g = 0.0
            r.show_level(lv, g)
        if self.music_row is not None and self.music is not None:
            r = self.music_row
            r.shape.set_pos(t)
            km = int((t - self.part_start - self.music.start) / exporter.LEVEL_STEP)
            lv = self.music_levels[km] if playing and 0 <= km < len(self.music_levels) else None
            r.show_level(lv, self.music_gain() if playing else 0.0)


def edit_titles(item) -> list[str]:
    """The sound tracks the editor works with: the file's, or "Sound" for its one track (a file with one track lists
    none)."""
    if item is None or item.kind == "screenshot":
        return []
    return list(item.tracks or []) or (["Sound"] if getattr(item, "audio", 0) or item.kind == "audio" else [])


class Editor(QWidget, EditorExtras):
    back = Signal()
    deleteRequested = Signal(str)
    _ready = Signal(object)

    def __init__(self, settings, library, notify):
        super().__init__()
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.s, self.library, self.notify = settings, library, notify
        self.item = None
        self.view = None
        self.exporter = exporter.Exporter(settings)
        self.exporter.progress.connect(self._progress)
        self.exporter.finished.connect(self._exported)
        self._ready.connect(lambda fn: fn())
        self._last_saved = ""
        self.tracks: list[str] = []         # the clip's sound tracks, as the editor names them
        self._music_aid: int | None = None  # the music's sound in the player

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        # the strip at the top (its empty space still moves the window: the window buttons sit over its right end)
        strip = QWidget()
        strip.setObjectName("toolStrip")
        strip.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        strip.setFixedHeight(52)
        sl = QHBoxLayout(strip)
        sl.setContentsMargins(12, 10, 160, 6)
        sl.setSpacing(6)
        self.back_btn = button("Clips", "ghost", "back")
        self.back_btn.setToolTip(theme.tip("Back to all clips", "Esc"))
        self.back_btn.clicked.connect(self.close_clip)
        sl.addWidget(self.back_btn)
        sl.addSpacing(6)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.title = theme.label("", "Subtitle")
        self.sub = theme.label("", "Caption", "dim")
        titles.addWidget(self.title)
        titles.addWidget(self.sub)
        sl.addLayout(titles, 1)
        self.star_btn = theme.icon_button("star", "Star", 16, True)
        self.star_btn.toggled.connect(self._star)
        self.rename_btn = theme.icon_button("rename", "Rename (F2)", 16)
        self.rename_btn.clicked.connect(self._rename)
        self.folder_btn = theme.icon_button("folder", "Show in folder", 16)
        self.folder_btn.clicked.connect(lambda: self.item and show_in_folder(self.item.path))
        self.copy_btn = theme.icon_button("copy", "Copy the file, to paste in a chat or folder (Ctrl+C)", 16)
        self.copy_btn.clicked.connect(self._copy)
        self.delete_btn = theme.icon_button("delete", "Delete (Del)", 16)
        self.delete_btn.clicked.connect(lambda: self.item and self.deleteRequested.emit(self.item.path))
        for b in (self.star_btn, self.rename_btn, self.copy_btn, self.folder_btn, self.delete_btn):
            sl.addWidget(b)
        root.addWidget(strip)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        root.addLayout(body, 1)
        left = QVBoxLayout()
        left.setContentsMargins(16, 12, 16, 0)
        left.setSpacing(0)
        body.addLayout(left, 1)
        self.stage = QFrame()
        self.stage.setStyleSheet("QFrame { background: #000000; border-radius: 8px; }")
        self.stage_lay = QVBoxLayout(self.stage)
        self.stage_lay.setContentsMargins(0, 0, 0, 0)
        left.addWidget(self.stage, 1)
        self.audio_badge = QLabel()
        self.audio_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.audio_badge.setStyleSheet("background: transparent; color: #a0a0aa;")

        # transport
        tr = QWidget()
        tr.setObjectName("transportRow")
        tl = QHBoxLayout(tr)
        tl.setContentsMargins(0, 10, 0, 4)
        tl.setSpacing(4)
        self.play_btn = theme.icon_button("play", "Play (Space)", 18)
        self.play_btn.clicked.connect(lambda: self.view and self.view.toggle())
        self.prev_btn = theme.icon_button("frame_prev", "One frame back (←)", 16)
        self.prev_btn.clicked.connect(lambda: self._step(-1))
        self.next_btn = theme.icon_button("frame_next", "One frame on (→)", 16)
        self.next_btn.clicked.connect(lambda: self._step(1))
        self.time = QLabel("0:00.0 / 0:00.0")
        self.time.setFont(look.tabular("Body"))
        self.time.setMinimumWidth(140)
        tl.addWidget(self.play_btn)
        tl.addWidget(self.prev_btn)
        tl.addWidget(self.next_btn)
        tl.addSpacing(8)
        tl.addWidget(self.time)
        tl.addStretch(1)
        tl.addWidget(self._frame_button())
        tl.addSpacing(10)
        vol_icon = QLabel()
        vol_icon.setPixmap(theme.icon("volume", "dim").pixmap(16, 16))
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 150)
        self.volume.setValue(100)
        self.volume.setFixedWidth(96)
        self.volume.setAccessibleName("Volume")
        self.volume.setToolTip("How loud you hear it (not saved)")
        self.volume.valueChanged.connect(lambda v: self.view and self.view.set_volume(v))
        tl.addWidget(vol_icon)
        tl.addWidget(self.volume)
        left.addWidget(tr)
        self.transport = tr
        self.timeline = Timeline()
        self.timeline.seek.connect(lambda t: self.view and self.view.seek(t))
        self.timeline.rangeChanged.connect(self._range_changed)
        left.addWidget(self.timeline)
        self.mixer = TrackMixer(settings)
        self.mixer.changed.connect(lambda: self._sound_apply.start())
        self.mixer.menuWanted.connect(self._row_menu)
        self.mixer.musicWanted.connect(self._add_music)
        self.mixer.seek.connect(lambda t: self.view and self.view.seek(t))
        left.addWidget(self.mixer)
        left.addSpacing(10)
        self._sound_apply = QTimer(self, singleShot=True, interval=60, timeout=self._sound_changed)
        self._meters = QTimer(self, interval=33, timeout=lambda: self.view and self.mixer.show_at(self.view.time, True))
        self._auto_heard = False        # "What you hear" was chosen for you, when a track changed

        # the inspector
        ins = QWidget()
        ins.setObjectName("inspector")
        ins.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        ins.setFixedWidth(312)
        outer = QVBoxLayout(ins)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        # the choices scroll when the window is short; saving stays in sight at the bottom
        scroll = QScrollArea()
        scroll.setObjectName("inspectorScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("inspectorBody")
        il = QVBoxLayout(inner)
        il.setContentsMargins(16, 14, 16, 10)
        il.setSpacing(10)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)
        foot = QVBoxLayout()
        foot.setContentsMargins(16, 6, 16, 16)
        foot.setSpacing(10)
        outer.addLayout(foot)
        il.addWidget(theme.label("Part to save", "Strong"))
        self.range_text = QLabel("")
        self.range_text.setFont(look.tabular("Body"))
        il.addWidget(self.range_text)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.in_btn = button("Start here", None)
        self.in_btn.setToolTip(theme.tip("Start the part at the playhead", "I"))
        self.in_btn.clicked.connect(self.set_in)
        self.out_btn = button("End here", None)
        self.out_btn.setToolTip(theme.tip("End the part at the playhead", "O"))
        self.out_btn.clicked.connect(self.set_out)
        row.addWidget(self.in_btn)
        row.addWidget(self.out_btn)
        il.addLayout(row)
        self._build_parts(il)
        self.whole_btn = button("Use the whole clip", "link")
        self.whole_btn.clicked.connect(lambda: self.timeline.set_range(0, self.timeline.duration))
        links = QHBoxLayout()
        links.setSpacing(12)
        links.addWidget(self.whole_btn)
        links.addWidget(self.join_btn)
        links.addStretch(1)
        il.addLayout(links)
        il.addWidget(hline())
        il.addWidget(theme.label("Save as", "Strong"))
        self.options: dict[str, OptionCard] = {}
        for key, (title, text) in exporter.PRESETS.items():
            c = OptionCard(key, title, text)
            c.picked.connect(self._pick)
            self.options[key] = c
            il.addWidget(c)
        # for sharing: where it's going, and a size of your own
        self.target = QComboBox()
        self.target.setAccessibleName("Where it's going")
        for t in exporter.TARGETS:
            self.target.addItem(t.name, t.key)
        self.target.activated.connect(lambda _: self._choice("export_target", self.target.currentData()))
        self.custom_mb = QSpinBox()
        self.custom_mb.setRange(1, 4000)
        self.custom_mb.setSuffix(" MB")
        self.custom_mb.setPrefix("Under ")
        self.custom_mb.setAccessibleName("Size limit, in megabytes")
        self.custom_mb.setKeyboardTracking(False)
        self.custom_mb.valueChanged.connect(lambda v: self._choice("export_mb", int(v)))
        self.options["share"].extra.addWidget(self.target)
        self.options["share"].extra.addWidget(self.custom_mb)
        # GIF: its width and frame rate
        grow = QHBoxLayout()
        grow.setSpacing(6)
        self.gif_width = QComboBox()
        self.gif_width.setAccessibleName("GIF width")
        for w, text in exporter.GIF_WIDTHS:
            self.gif_width.addItem(text, w)
        self.gif_width.activated.connect(lambda _: self._choice("gif_width", self.gif_width.currentData()))
        self.gif_fps = QComboBox()
        self.gif_fps.setAccessibleName("GIF frames a second")
        for f, text in exporter.GIF_FPS:
            self.gif_fps.addItem(text, f)
        self.gif_fps.activated.connect(lambda _: self._choice("gif_fps", self.gif_fps.currentData()))
        grow.addWidget(self.gif_width, 1)
        grow.addWidget(self.gif_fps, 1)
        self.options["gif"].extra.addLayout(grow)
        self.audio_fmt = QComboBox()
        self.audio_fmt.setAccessibleName("Sound format")
        for k, text in exporter.AUDIO_FORMATS:
            self.audio_fmt.addItem(text, k)
        self.audio_fmt.activated.connect(lambda _: self._choice("export_audio_format", self.audio_fmt.currentData()))
        self.options["audio"].extra.addWidget(self.audio_fmt)
        self.hint = theme.label("", "Caption")
        self.hint.setWordWrap(True)
        il.addWidget(self.hint)
        # the picture: as it is or upright, and how fast
        il.addWidget(hline())
        il.addWidget(theme.label("Picture", "Strong"))
        self.picture_note = theme.label("", "Caption", "dim")
        self.picture_note.setWordWrap(True)
        il.addWidget(self.picture_note)
        self.shape = Segmented(["As it is", "Upright 9:16"], icons=["fit", "vertical"])
        self.shape.setAccessibleName("Shape")
        self.shape.changed.connect(lambda i: self._choice("export_shape", ("keep", "vertical")[i]))
        self.fill = Segmented(["Crop", "Blurred sides"])
        self.fill.setAccessibleName("Fill the upright picture")
        self.fill.changed.connect(lambda i: self._choice("export_fill", ("crop", "blur")[i]))
        self.crop_pos = QSlider(Qt.Orientation.Horizontal)
        self.crop_pos.setRange(0, 100)
        self.crop_pos.setValue(50)
        self.crop_pos.setAccessibleName("Which part is kept, from the left to the right")
        self.crop_pos.setToolTip("Which part of the picture is kept: drag to the left or the right")
        self.crop_pos.valueChanged.connect(lambda _: (self._crop_preview(), self._update_hint()))
        self.speed = QComboBox()
        self.speed.setAccessibleName("Speed")
        for v, text in exporter.SPEEDS:
            self.speed.addItem(text, v)
        self.speed.activated.connect(lambda _: self._choice("export_speed", float(self.speed.currentData())))
        self.picture_rows = []
        for label, w in (("Shape", self.shape), ("Fill", self.fill), ("Part", self.crop_pos), ("Speed", self.speed)):
            box = QWidget()
            row = QHBoxLayout(box)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            lab = theme.label(label, "Body", "dim")
            lab.setFixedWidth(LABEL_W)
            row.addWidget(lab)
            row.addWidget(w, 1)
            il.addWidget(box)
            self.picture_rows.append(box)
        self.fill_row, self.part_row = self.picture_rows[1], self.picture_rows[2]
        self._build_picture(il)
        il.addWidget(hline())
        il.addWidget(theme.label("Sound", "Strong"))
        srow = QHBoxLayout()
        srow.setSpacing(8)
        slab = theme.label("Tracks", "Body", "dim")
        slab.setFixedWidth(LABEL_W)
        srow.addWidget(slab)
        self.sound = QComboBox()
        self.sound.setAccessibleName("Sound saved")
        self.sound.setToolTip("Which sound goes into the saved file")
        self.sound.currentIndexChanged.connect(lambda _: self._mix_changed())
        self.sound.activated.connect(lambda _: setattr(self, "_auto_heard", False))
        srow.addWidget(self.sound, 1)
        il.addLayout(srow)
        self.mix_note = theme.label("", "Caption")
        self.mix_note.setWordWrap(True)
        il.addWidget(self.mix_note)
        self._build_sound(il)
        il.addWidget(hline())
        self._build_captions(il)
        il.addStretch(1)
        il.addWidget(hline())
        self.about = theme.label("", "Caption", "dim")
        self.about.setWordWrap(True)
        self.about.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        il.addWidget(self.about)
        # saving: progress, result
        self.status = QWidget()
        st = QVBoxLayout(self.status)
        st.setContentsMargins(0, 0, 0, 0)
        st.setSpacing(6)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        self.status_text = theme.label("", "Caption")
        self.status_text.setWordWrap(True)
        res = QHBoxLayout()
        res.setSpacing(6)
        self.res_show = button("Show", "ghost", "folder")
        self.res_show.clicked.connect(lambda: self._last_saved and show_in_folder(self._last_saved))
        self.res_copy = button("Copy", "ghost", "copy")
        self.res_copy.clicked.connect(lambda: self._last_saved and (copy_file([self._last_saved]),
                                                                    self.notify("Copied. Paste it in a chat or a folder.", "good")))
        self.res_open = button("Open", "ghost", "play")
        self.res_open.clicked.connect(lambda: self._last_saved and self.load(self._last_saved))
        res.addWidget(self.res_open)
        res.addWidget(self.res_show)
        res.addWidget(self.res_copy)
        res.addStretch(1)
        st.addWidget(self.bar)
        st.addWidget(self.status_text)
        st.addLayout(res)
        self.res_row = [self.res_show, self.res_copy, self.res_open]
        self.status.hide()
        foot.addWidget(self.status)
        brow = QHBoxLayout()
        self.cancel_btn = button("Cancel")
        self.cancel_btn.clicked.connect(self.exporter.cancel)
        self.cancel_btn.hide()
        self.save_btn = accent_button("Save")
        self.save_btn.setToolTip(theme.tip("Save the part as a new file; the clip itself stays as it is", "Ctrl+S"))
        self.save_btn.clicked.connect(self.save)
        brow.addWidget(self.cancel_btn)
        brow.addWidget(self.save_btn, 1)
        foot.addLayout(brow)
        body.addWidget(ins)
        self.inspector = ins

        self.preset = "copy"
        self._load_choices()
        self._pick(settings["export_preset"] if settings["export_preset"] in exporter.PRESETS else "copy")
        self.keys = Bindings(settings, self, {
            "key_play": lambda: self.view and self.view.toggle(),
            "key_play_only": lambda: self.view and self.view.set_paused(False),
            "key_pause": lambda: self.view and self.view.set_paused(True),
            "key_frame_back": lambda: self._step(-1), "key_frame_on": lambda: self._step(1),
            "key_second_back": lambda: self._jump(-1), "key_second_on": lambda: self._jump(1),
            "key_five_back": lambda: self._jump(-5), "key_five_on": lambda: self._jump(5),
            "key_to_start": lambda: self.view and self.view.seek(0),
            "key_to_end": lambda: self.view and self.view.seek(self.timeline.duration),
            "key_set_in": self.set_in, "key_set_out": self.set_out,
            "key_go_in": lambda: self.view and self.view.seek(self.timeline.a),
            "key_go_out": lambda: self.view and self.view.seek(self.timeline.b),
            "key_save_part": self.save, "key_close": self.close_clip, "key_editor_rename": self._rename,
            "key_editor_copy": self._copy, "key_split": self.split_here, "key_drop_part": self.drop_part,
            "key_save_frame": self.save_frame,
            "key_editor_delete": lambda: self.item and self.deleteRequested.emit(self.item.path)})
        settings.changed.connect(lambda k: k in self.keys.shortcuts and self._key_tips())
        self._key_tips()

    def _key_tips(self):
        """Tooltips with the keys chosen in Settings."""
        t = lambda key: hotkeys.tip(self.s, key)   # noqa: E731
        self.back_btn.setToolTip(theme.tip("Back to all clips", t("key_close")))
        self.rename_btn.setToolTip(theme.tip("Rename", t("key_editor_rename")))
        self.copy_btn.setToolTip(theme.tip("Copy the file, to paste in a chat or folder", t("key_editor_copy")))
        self.delete_btn.setToolTip(theme.tip("Delete", t("key_editor_delete")))
        self.prev_btn.setToolTip(theme.tip("One frame back", t("key_frame_back")))
        self.next_btn.setToolTip(theme.tip("One frame on", t("key_frame_on")))
        self.in_btn.setToolTip(theme.tip("Start the part at the playhead", t("key_set_in")))
        self.out_btn.setToolTip(theme.tip("End the part at the playhead", t("key_set_out")))
        self.split_btn.setToolTip(theme.tip("Split the clip at the playhead: each part can be left out, or its "
                                            "sound changed", t("key_split")))
        self.drop_btn.setToolTip(theme.tip("Leave out the part at the playhead, or keep it again (split the clip "
                                           "first)", t("key_drop_part")))
        self.frame_save_act.setText("Save this frame as a picture" + (f"\t{t('key_save_frame')}"
                                                                      if t("key_save_frame") else ""))
        self.save_btn.setToolTip(theme.tip("Save the part as a new file; the clip itself stays as it is", t("key_save_part")))
        self._paused(self.view.paused if self.view else True)

    # ---------------------------------------------------------------- opening a file
    def _ensure_view(self):
        if self.view is None:
            from .player import VideoView
            self.view = VideoView()
            self.view.timeChanged.connect(self._time)
            self.view.durationChanged.connect(self._duration)
            self.view.pauseChanged.connect(self._paused)
            self.view.failed.connect(lambda msg: self.notify(f"This file can't be played: {msg}", "bad"))
            self.view.clicked.connect(lambda: self.view.toggle())
            self.view.loaded.connect(lambda: (self._extras_loaded(), self._sound_changed()))
            self.stage_lay.addWidget(self.view)
            lay = QVBoxLayout(self.view)
            lay.addWidget(self.audio_badge)
            self.audio_badge.hide()

    def load(self, path: str):
        item = self.library.get(path)
        if item is None:
            self.notify("That file isn't there any more.", "warn")
            return
        path = item.path
        self.item = item
        self._ensure_view()
        self.title.setText(item.title)
        self.sub.setText(f"{kind_name(item)}  ·  {item.when_text()}  ·  {size_text(item.size)}")
        self.star_btn.blockSignals(True)
        self.star_btn.setChecked(item.starred)
        theme.set_button_icon(self.star_btn, "star_fill" if item.starred else "star", "accent" if item.starred else "auto")
        self.star_btn.blockSignals(False)
        picture = item.kind != "audio"
        moving = item.kind != "screenshot"
        self.transport.setVisible(moving)
        self.timeline.setVisible(moving)
        for w in (self.in_btn, self.out_btn, self.whole_btn, self.save_btn, self.sound, self.mix_note, self.hint,
                  self.range_text):
            w.setEnabled(moving)
        for c in self.options.values():
            c.setVisible(moving)
        self.audio_badge.setVisible(not picture)
        if not picture:
            self.audio_badge.setPixmap(theme.icon("mic", "dim").pixmap(64, 64))
        self.timeline.reset(item.duration, list(item.markers or []), picture)
        self.tracks = edit_titles(item)
        self._music_aid = None
        self._fill_tracks(item)
        self._extras_load(item)
        self.mixer.set_span(item.duration, 0.0, item.duration, [])
        self.frame_btn.setEnabled(picture and moving)
        for w in (self.split_btn, self.drop_btn):
            w.setEnabled(moving)
        self.status.hide()
        self._about(item)
        self.view.load(path, 0.0, paused=True)
        self.view.set_volume(self.volume.value())
        self.crop_pos.blockSignals(True)
        self.crop_pos.setValue(50)
        self.crop_pos.blockSignals(False)
        self._picture_state()
        self._update_hint()
        if moving:
            dur = item.duration
            threading.Thread(target=self._pictures, args=(path, dur, picture), daemon=True).start()

    def _pictures(self, path: str, dur: float, picture: bool):
        strip = exporter.filmstrip(path, dur) if picture and dur else ("", 0, 0, 0.0)

        def show_strip():
            if self.item and self.item.path == path and strip[0]:
                self.timeline.strip = QPixmap(strip[0])
                self.timeline.strip_cols, self.timeline.strip_n, self.timeline.strip_each = strip[1], strip[2], strip[3]
                self.timeline.update()
        self._ready.emit(show_strip)
        wave = exporter.waveform(path, 0)

        def show_wave():
            if self.item and self.item.path == path:
                self.timeline.wave = wave
                self.timeline.update()
        self._ready.emit(show_wave)
        n = len(self.tracks) if self.item and self.item.path == path else 0
        if n >= 1:
            levels = exporter.track_levels(path, n)
            self._ready.emit(lambda: self.item and self.item.path == path and self.mixer.set_levels(levels))

    def _fill_tracks(self, item):
        titles = self.tracks
        self._auto_heard = False
        self.mixer.load(item, titles)
        self.sound.blockSignals(True)
        self.sound.clear()
        if len(titles) > 1:
            self.sound.addItem("Every track", "all")
            self.sound.addItem("What you hear", "heard")
            for i, t in enumerate(titles):
                self.sound.addItem(f"{t} only", f"t:{i}")
        else:
            self.sound.addItem("With sound", "all")
        self.sound.addItem("No sound", "none")
        self.sound.blockSignals(False)
        self._picture_state()
        self._mix_changed()

    def _sound_value(self) -> str:
        v = self.sound.currentData() or "all"
        return self.mixer.sound_key() if v == "heard" else v

    def _sound_changed(self):
        """A track turned up, down, on, off or heard alone: played so, and (unless another choice was made) saved so."""
        if self.view is not None and self.item is not None:
            aid, graph = self.mixer.playback(self._music_aid, self.timeline.b) if self.tracks else (1, "")
            self.view.set_sound(aid, graph)
            if self.view.paused:
                self.mixer.show_at(self.view.time, False)
        default = self.mixer.level_default()
        cur = self.sound.currentData()
        if not default and cur == "all" and self.sound.findData("heard") >= 0:
            self.sound.setCurrentIndex(self.sound.findData("heard"))
            self._auto_heard = True
        elif default and cur == "heard" and self._auto_heard:
            self.sound.setCurrentIndex(self.sound.findData("all"))
            self._auto_heard = False
        self._mix_changed()

    def _mix_changed(self):
        """Under the sound choice: what it saves."""
        v = self.sound.currentData()
        text, role = "", "dim"
        audio = self.preset == "audio"
        if v == "heard":
            what = self.mixer.describe()
            if not what:
                text, role = "Nothing is heard: switch a track on in Sound, under the timeline.", "bad"
            else:
                text = f"{what}, mixed into one track." if " and " in what else f"{what}, as you hear it."
        elif v == "all" and self.item and len(self.tracks) > 1:
            text = "Each track in a file of its own." if audio else "Every track, each on its own."
            if self.mixer.export_fx(False):
                text += " The changes made in a track are in it."
            if not self.mixer.level_default():
                text += " Volumes and tracks switched off aren't: choose What you hear for those."
            if self.mixer.edit_music() is not None:
                text += (" The music isn't in these files: choose What you hear to have it." if audio
                         else " The music as a track of its own.")
        elif v == "none" and audio:
            text, role = "Sound only needs some sound: choose what to keep.", "warn"
        self.mix_note.setText(text)
        self.mix_note.setVisible(bool(text))
        self.mix_note.setProperty("role", role)
        self.mix_note.style().unpolish(self.mix_note)
        self.mix_note.style().polish(self.mix_note)
        self._update_hint()

    def _about(self, item):
        lines = []
        if item.width:
            lines.append(f"{item.width} × {item.height}")
        if item.kind != "screenshot" and item.duration:
            lines.append(f"{clock(item.duration)} long")
        if item.tracks:
            lines.append(f"{len(item.tracks)} sound track{'s' if len(item.tracks) != 1 else ''}: " + ", ".join(item.tracks))
        lines.append(size_text(item.size))
        lines.append(time.strftime("Saved %d %B %Y, %H:%M", time.localtime(item.created)).replace(" 0", " "))
        lines.append(os.path.normpath(item.path))
        self.about.setText("\n".join(lines))

    def close_clip(self):
        if self.view:
            self.view.set_paused(True)
        self.back.emit()

    def unload(self):
        if self.view:
            self.view.unload()
        self.item = None

    # ---------------------------------------------------------------- playing
    def _time(self, t: float):
        self.timeline.set_pos(t)
        d = self.timeline.duration
        self.time.setText(f"{clock(t)} / {clock(d)}")
        self._extras_tick(t)
        if self.view is not None and self.view.paused:
            self.mixer.show_at(t, False)

    def _duration(self, d: float):
        self.timeline.set_duration(d)
        self._range_changed(self.timeline.a, self.timeline.b)
        self._parts_ui()

    def _paused(self, paused: bool):
        if paused:
            self._meters.stop()
            if self.view is not None:
                self.mixer.show_at(self.view.time, False)
        else:
            self._meters.start()
        theme.set_button_icon(self.play_btn, "play" if paused else "pause")
        self.play_btn.setToolTip(theme.tip("Play" if paused else "Pause", hotkeys.tip(self.s, "key_play")))

    def _step(self, n: int):
        if self.view:
            self.view.set_paused(True)
            self.view.step(n)

    def _jump(self, dt: float):
        if self.view:
            self.view.seek(self.view.time + dt)

    def set_in(self):
        if self.view and self.timeline.duration:
            t = self.view.time
            self.timeline.set_range(t, max(self.timeline.b, t + 0.1))

    def set_out(self):
        if self.view and self.timeline.duration:
            t = self.view.time
            self.timeline.set_range(min(self.timeline.a, t - 0.1), t)

    def _range_changed(self, a: float, b: float):
        kept = self.timeline.kept_seconds()
        size = f"{kept:.1f} of {b - a:.1f} s" if abs(kept - (b - a)) > 0.05 else f"{b - a:.1f} s"
        self.range_text.setText(f"{clock(a)}  –  {clock(b)}     {size}")
        self.mixer.set_span(self.timeline.duration, a, b, self._dropped_spans())
        if self.mixer.music is not None:
            self._sound_apply.start()           # the music starts with the part
        self._preview_text(self.view.time if self.view else 0.0)
        self._update_hint()

    # ---------------------------------------------------------------- saving
    def _load_choices(self):
        s = self.s
        self.target.setCurrentIndex(max(0, self.target.findData(s["export_target"])))
        self.custom_mb.blockSignals(True)
        self.custom_mb.setValue(int(s["export_mb"] or 20))
        self.custom_mb.blockSignals(False)
        self.gif_width.setCurrentIndex(max(0, self.gif_width.findData(int(s["gif_width"]))))
        self.gif_fps.setCurrentIndex(max(0, self.gif_fps.findData(int(s["gif_fps"]))))
        self.shape.set_current(1 if s["export_shape"] == "vertical" else 0, animate=False)
        self.fill.set_current(1 if s["export_fill"] == "blur" else 0, animate=False)
        self.speed.setCurrentIndex(max(0, self.speed.findData(float(s["export_speed"] or 1.0))))
        self.audio_fmt.setCurrentIndex(max(0, self.audio_fmt.findData(s["export_audio_format"])))

    def _choice(self, key: str, value):
        """A choice in Save as: kept for next time, and shown."""
        self.s.set(key, value)
        self._picture_state()
        self._preview_picture()
        self._update_hint()

    def _pick(self, key: str):
        self.preset = key
        self.s.set("export_preset", key)
        for k, c in self.options.items():
            c.set_on(k == key)
        self._picture_state()
        self._mix_changed()

    def _job(self) -> exporter.Job:
        """What Save would make now."""
        it = self.item
        a, b = self.timeline.a, self.timeline.b
        return exporter.Job(
            it.path if it else "", a, b, self.preset, int(self.custom_mb.value()), self._sound_value(),
            list(self.tracks) if it else [], it.width if it else 0, it.height if it else 0,
            (it.fps if it and it.fps else (self.view.fps if self.view else 60.0)),
            target=self.target.currentData() or "discord", shape=("keep", "vertical")[self.shape.current],
            fill=("crop", "blur")[self.fill.current], crop_pos=self.crop_pos.value() / 100,
            speed=float(self.speed.currentData() or 1.0), gif_width=int(self.gif_width.currentData() or 480),
            gif_fps=int(self.gif_fps.currentData() or 15), hdr=bool(it.hdr) if it else False,
            audio_format=self.audio_fmt.currentData() or "mp3", edit=self._edit())

    def _picture_state(self):
        """Which choices count for the way it's saved, and the preview cropped as an upright export will be."""
        share, copy, gif = self.preset == "share", self.preset == "copy", self.preset == "gif"
        audio = self.preset == "audio"
        tgt = exporter.TARGET.get(self.target.currentData() or "", exporter.TARGETS[0])
        self.target.setVisible(share)
        self.custom_mb.setVisible(share and tgt.limit_mb < 0)
        self.gif_width.setVisible(gif)
        self.gif_fps.setVisible(gif)
        self.audio_fmt.setVisible(audio)
        forced = share and tgt.vertical
        upright = not copy and not audio and (forced or self.shape.current == 1)
        self.shape.setEnabled(not copy and not audio and not forced)
        self.speed.setEnabled(not copy)
        self.fill.setEnabled(not copy and not audio)
        self.crop_pos.setEnabled(not copy and not audio)
        self.fill_row.setVisible(upright)
        self.part_row.setVisible(upright and self.fill.current == 0)
        for box, w in zip(self.picture_rows, (self.shape, self.fill, self.crop_pos, self.speed)):
            for lab in box.findChildren(QLabel):
                lab.setEnabled(w.isEnabled())
        note = ("Same quality keeps the picture as it was recorded: choose another way to save to change its shape, "
                "speed, zoom, colour or text." if copy else "Sound only keeps no picture; the speed still counts." if audio
                else f"{tgt.name} take{'s' if ' and ' not in tgt.name else ''} upright videos." if forced
                else "")
        self.picture_note.setText(note)
        self.picture_note.setVisible(bool(note))
        self.sound.setEnabled(not gif and self.item is not None and self.item.kind != "screenshot")
        i = self.sound.findData("all")
        if i >= 0 and self.sound.count() > 2:
            self.sound.setItemText(i, "Every track, each in a file" if audio else "Every track")
        self._extras_state()
        self._crop_preview()

    def _crop_preview(self):
        """The player shows the part of the picture the save keeps: the zoom, then an upright crop inside it."""
        if self.view is None:
            return
        it = self.item
        if not it or it.kind in ("screenshot", "audio") or not it.width:
            self.view.set_crop("")
            return
        job = self._job()
        W, H = it.width, it.height
        x0, y0, w0, h0 = 0.0, 0.0, float(W), float(H)
        if job.preset not in ("copy", "audio"):
            zr = edits.zoom_rect(job.edit.zoom, W, H)
            if zr:
                x0, y0, w0, h0 = (float(v) for v in zr)
        if job.vertical and job.fill == "crop":
            cw = min(W, int(H * 9 / 16) // 2 * 2)
            ch = min(H, int(W * 16 / 9) // 2 * 2)
            x = int((W - cw) * self.crop_pos.value() / 100)
            y = (H - ch) // 2
            k = w0 / W
            x0, y0, w0, h0 = x0 + x * k, y0 + y * k, cw * k, ch * k
        if (int(x0), int(y0), int(w0), int(h0)) == (0, 0, W, H):
            self.view.set_crop("")
        else:
            self.view.set_crop(f"{int(w0)}x{int(h0)}+{int(x0)}+{int(y0)}")

    def _update_hint(self):
        """Under the ways to save: what it will be, and anything to know first."""
        self.hint.setProperty("role", "dim")
        lines: list[str] = []
        role = "dim"
        it = self.item
        if it and self.preset == "audio":
            job = self._job()
            outs = exporter.sound_paths(job)
            if not outs:
                lines.append("Choose the sound to keep: Sound only can't be saved without it.")
                role = "warn"
            else:
                lines.append(exporter.AUDIO_NOTES.get(job.audio_format, ""))
                if len(outs) > 1:
                    lines.append(f"{len(outs)} files, one for each track.")
                if job.speed != 1:
                    lines.append(f"{job.out_seconds:.1f} s long at {job.speed:g}×.")
        elif it and self.timeline.b > self.timeline.a and self.preset != "copy":
            job = self._job()
            plan = exporter.plan(job)
            if self.preset == "share":
                lines.append(job.tgt.note)
            if isinstance(plan, str):
                lines.append(plan)
                role = "warn"
            elif self.preset == "gif":
                secs = job.out_seconds
                lines.append(f"{plan.width} × {plan.height}, {plan.fps:g} frames a second, no sound.")
                if secs > 15:
                    lines.append(f"GIFs get big fast: this one is {secs:.0f} s long. Under 10 s is best.")
                    role = "warn"
            else:
                rate = f", {plan.video_kbps / 1000:.1f} Mbit/s" if plan.video_kbps else ""
                lines.append(f"{plan.width} × {plan.height} at {plan.fps:g} frames a second{rate}."
                             + (f" ({plan.note[0].upper() + plan.note[1:]}.)" if plan.note else ""))
                t = job.tgt
                if self.preset == "share" and t.longest and job.out_seconds > t.longest:
                    lines.append(f"Longer than {t.longest // 60}:{t.longest % 60:02d}: {t.name} takes that only "
                                 "with Premium.")
                    role = "warn"
            if job.speed != 1 and not isinstance(plan, str):
                lines.append(f"{job.out_seconds:.1f} s long at {job.speed:g}×." + (
                    " Slow motion is smoothest from clips recorded at a high frame rate." if job.speed < 1 and
                    (job.fps or 60) * job.speed < 30 else ""))
            if job.hdr:
                lines.append("This clip is in HDR: it's saved in SDR, so it looks right everywhere.")
        if it and it.kind != "screenshot":
            more, more_role = self._extras_hint(self._job())
            lines += more
            if more_role == "warn":
                role = "warn"
        text = "\n".join(x for x in lines if x)
        self.hint.setText(text)
        self.hint.setProperty("role", role)
        self.hint.setVisible(bool(text))
        self.hint.style().unpolish(self.hint)
        self.hint.style().polish(self.hint)

    def save(self):
        if not self.item or self.exporter.busy or self.item.kind == "screenshot":
            return
        job = self._job()
        if (self.sound.currentData() == "heard" and not self.mixer.heard()) or (
                job.preset == "audio" and not exporter.sound_paths(job)):
            self.sound.setFocus()
            self._mix_changed()
            return
        plan = exporter.plan(job) if job.preset not in ("copy", "audio") else None
        if isinstance(plan, str):
            self._update_hint()
            return
        self.status.show()
        self.bar.show()
        self.bar.setValue(0)
        self.status_text.setProperty("role", "dim")
        self.status_text.setText("Saving…")
        for w in self.res_row:
            w.hide()
        self.save_btn.setEnabled(False)
        self.cancel_btn.show()
        self.exporter.start(job)

    def _progress(self, f: float):
        self.bar.setValue(int(f * 1000))
        self.status_text.setText(f"Saving… {int(f * 100)} %")

    def _exported(self, ok: bool, path: str, msg: str):
        self.save_btn.setEnabled(True)
        self.cancel_btn.hide()
        self.bar.hide()
        self.status_text.setProperty("role", "good" if ok else "bad")
        self.status_text.style().unpolish(self.status_text)
        self.status_text.style().polish(self.status_text)
        if ok:
            saved = [p for p in (self.exporter.saved or [path]) if os.path.exists(p)] or [path]
            self._last_saved = path
            size = sum(os.path.getsize(p) for p in saved if os.path.exists(p))
            if len(saved) > 1:
                self.status_text.setText(f"Saved {len(saved)} files, one for each track ({size_text(size)})")
            else:
                self.status_text.setText(f"Saved as {Path(path).name} ({size_text(size)})")
            for w in self.res_row:
                w.show()
            for p in saved:
                self.library.add(p)
        else:
            self.status_text.setText(msg)

    # ---------------------------------------------------------------- the file
    def _star(self, on: bool):
        if self.item:
            self.library.set_star(self.item.path, on)
            theme.set_button_icon(self.star_btn, "star_fill" if on else "star", "accent" if on else "auto")

    def _copy(self):
        if self.item:
            copy_file([self.item.path])
            self.notify("Copied. Paste it in a chat or a folder.", "good")

    def _rename(self):
        if not self.item:
            return
        path = self.item.path
        d = RenameDialog(self.window(), path)
        if d.exec() and d.new_path:
            was = self.view.time if self.view else 0.0
            if self.view:
                self.view.unload()
            if rename_file(self.library, path, d.new_path):
                self.library.scan()
                QTimer.singleShot(250, lambda: self._reload(d.new_path, was))
            else:
                self.notify("It couldn't be renamed. Is it open in another program?", "bad")
                self.view.load(path, was)

    def _reload(self, path: str, at: float):
        self.load(path)
        if self.view:
            self.view.load(path, at)

    def shutdown(self):
        self.exporter.cancel()
        self.speech.cancel()
        if self.view:
            self.view.shutdown()


def rename_file(library, old: str, new: str) -> bool:
    try:
        os.replace(old, new)
    except OSError:
        return False
    side = old + ".json"
    if os.path.exists(side):
        try:
            os.replace(side, new + ".json")
        except OSError:
            pass
    if os.path.normcase(old) in library.stars:
        library.stars.discard(os.path.normcase(old))
        library.set_star(new, True)
    library.remove(old)
    return True


# ---------------------------------------------------------------- the page

class ClipsPage(QWidget):
    goCapture = Signal()

    def __init__(self, settings, library, notify):
        super().__init__()
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.s, self.library, self.notify = settings, library, notify
        self.pending: dict[str, float] = {}       # deleted, waiting for Undo: path -> when
        self._flush_timer = QTimer(self, singleShot=True, interval=6000, timeout=self.flush_deletes)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack)

        # ---- the grid
        grid_page = QWidget()
        grid_page.setObjectName("page")
        gl = QVBoxLayout(grid_page)
        gl.setContentsMargins(28, 40, 20, 0)
        gl.setSpacing(14)
        head = QHBoxLayout()
        head.setSpacing(10)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(theme.label("Clips", "Title"))
        self.count = theme.label("", "Body", "dim")
        titles.addWidget(self.count)
        head.addLayout(titles, 1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search by name")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(theme.icon("search", "dim"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setFixedWidth(240)
        self.search.textChanged.connect(lambda _: self.refresh())
        head.addWidget(self.search, 0, Qt.AlignmentFlag.AlignBottom)
        gl.addLayout(head)
        bar = QHBoxLayout()
        self.filter = Segmented([f[0] for f in FILTERS])
        self.filter.changed.connect(lambda _: self.refresh())
        bar.addWidget(self.filter)
        self.starred = QToolButton()
        self.starred.setCheckable(True)
        self.starred.setText("Starred")
        self.starred.setIcon(theme.icon("star"))
        self.starred.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.starred.setProperty("kind", "text")
        self.starred.setMinimumHeight(theme.H_CONTROL)
        self.starred.toggled.connect(lambda on: (theme.set_button_icon(self.starred, "star_fill" if on else "star",
                                                                       "accent" if on else "auto"), self.refresh()))
        bar.addWidget(self.starred)
        bar.addStretch(1)
        gl.addLayout(bar)
        self.grid_stack = QStackedWidget()
        self.grid = CardGrid()
        self.grid.opened.connect(self.open)
        self.grid.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self._menu)
        self.grid.itemSelectionChanged.connect(self._selection)
        self.grid_stack.addWidget(self.grid)
        self.empty = EmptyState("clips", "Nothing saved yet", "", "Go to Capture")
        self.empty.button.clicked.connect(self.goCapture.emit)
        self.grid_stack.addWidget(self.empty)
        self.no_match = EmptyState("search", "Nothing matches", "Try other words, or show everything.", "Show everything")
        self.no_match.button.clicked.connect(self._show_all)
        self.grid_stack.addWidget(self.no_match)
        gl.addWidget(self.grid_stack, 1)
        self.stack.addWidget(grid_page)
        self.grid_page = grid_page

        # ---- the editor
        self.editor = Editor(settings, library, notify)
        self.editor.back.connect(self.show_grid)
        self.joiner = exporter.Joiner(settings)
        self.joiner.progress.connect(self._join_progress)
        self.joiner.finished.connect(self._joined)
        self._joining = 0
        # saving several at once, one after another, the whole of each
        self.batch = exporter.Exporter(settings)
        self.batch.progress.connect(self._batch_progress)
        self.batch.finished.connect(self._batch_one)
        self._batch: list = []
        self._batch_n = 0
        self._batch_saved: list[str] = []
        self._batch_failed = 0
        self.editor.deleteRequested.connect(lambda p: self.delete([p]))
        self.stack.addWidget(self.editor)

        self.keys = Bindings(settings, grid_page, {
            "key_clips_delete": lambda: self.delete(self.grid.paths()), "key_clips_rename": self._rename_selected,
            "key_clips_copy": lambda: self._copy(self.grid.paths()), "key_clips_search": self.search.setFocus})
        library.changed.connect(self.refresh)
        settings.changed.connect(lambda k: k in ("hotkey_save", "replay_seconds") and self._empty_text())
        self._empty_text()
        QApplication.instance().aboutToQuit.connect(self.flush_deletes)
        self.refresh()

    def _empty_text(self):
        secs = int(self.s["replay_seconds"])
        length = f"{secs // 60} minute{'s' if secs // 60 != 1 else ''}" if secs >= 60 and secs % 60 == 0 else f"{secs} seconds"
        self.empty.findChildren(QLabel)[-1].setText(
            f"Press {self.s['hotkey_save']} while you play to save the last {length} as a clip. "
            "Recordings, screenshots and microphone takes show up here too.")

    # ---------------------------------------------------------------- the list
    def refresh(self):
        kinds = FILTERS[self.filter.current][1]
        words = self.search.text().strip().lower().split()
        items = [i for i in self.library.all() if i.path not in self.pending]
        total = len(items)
        shown = [i for i in items if (kinds is None or i.kind in kinds) and (not self.starred.isChecked() or i.starred)
                 and all(w in i.title.lower() for w in words)]
        chosen = set(self.grid.paths())
        current = self.grid.currentItem().data(Qt.ItemDataRole.UserRole).path if self.grid.currentItem() else None
        self.grid.setUpdatesEnabled(False)
        self.grid.clear()
        for it in shown:
            w = QListWidgetItem()
            w.setData(Qt.ItemDataRole.UserRole, it)
            w.setData(Qt.ItemDataRole.AccessibleTextRole, f"{it.title}, {kind_name(it)}, {it.length_text()}")
            w.setToolTip(it.title)
            self.grid.addItem(w)
            if it.path in chosen:
                w.setSelected(True)
            if it.path == current:
                self.grid.setCurrentItem(w)
        self.grid.setUpdatesEnabled(True)
        size = sum(i.size for i in items)
        self.count.setText(f"{total} item{'s' if total != 1 else ''}  ·  {size_text(size)}" if total else "")
        self.grid_stack.setCurrentWidget(self.grid if shown else (self.empty if not total else self.no_match))

    def _show_all(self):
        self.search.clear()
        self.starred.setChecked(False)
        self.filter.set_current(0)
        self.refresh()

    def _selection(self):
        pass

    # ---------------------------------------------------------------- opening
    def open(self, path: str):
        if not os.path.exists(path):
            self.notify("That file isn't there any more.", "warn")
            return
        self.stack.setCurrentWidget(self.editor)
        self.editor.load(path)
        self.editor.setFocus()

    def show_grid(self):
        self.editor.unload()
        self.stack.setCurrentWidget(self.grid_page)
        self.grid.setFocus()

    # ---------------------------------------------------------------- actions
    def _menu(self, pos):
        it = self.grid.itemAt(pos)
        if it is None:
            return
        if not it.isSelected():
            self.grid.clearSelection()
            it.setSelected(True)
        paths = self.grid.paths()
        one = len(paths) == 1
        item = it.data(Qt.ItemDataRole.UserRole)
        m = QMenu(self)
        a_open = m.addAction(theme.icon("play"), "Open")
        a_open.setEnabled(one)
        a_folder = m.addAction(theme.icon("folder"), "Show in folder")
        k = lambda key: "\t" + hotkeys.tip(self.s, key) if self.s[key] else ""   # noqa: E731
        a_copy = m.addAction(theme.icon("copy"), "Copy" + ("" if one else f" {len(paths)} files") + k("key_clips_copy"))
        joinable = self._joinable(paths)
        a_join = m.addAction(theme.icon("join"), "Join into one video" if len(joinable) < 2 else
                             f"Join {len(joinable)} into one video")
        a_join.setEnabled(len(joinable) >= 2 and not self.joiner.busy)
        a_fade = m.addAction(theme.icon("join"), "Join, fading from one into the next")
        a_fade.setEnabled(len(joinable) >= 2 and not self.joiner.busy)
        a_fade.setVisible(len(joinable) >= 2)
        saveable = self._saveable(paths)
        save_menu = m.addMenu(theme.icon("export"), "Save each" if len(saveable) > 1 else "Save as")
        save_menu.setEnabled(bool(saveable) and not self.batch.busy and not self._batch)
        save_acts = {}
        for key in ("share", "high", "gif", "audio"):
            title = exporter.PRESETS[key][0]
            if key == "share":
                title += f": {exporter.TARGET.get(self.s['export_target'], exporter.TARGETS[0]).name}"
            elif key == "audio":
                title += f": {dict(exporter.AUDIO_FORMATS).get(self.s['export_audio_format'], 'MP3')}"
            save_acts[save_menu.addAction(title)] = key
        m.addSeparator()
        a_star = m.addAction(theme.icon("star"), "Remove the star" if item.starred else "Star")
        a_rename = m.addAction(theme.icon("rename"), "Rename…" + k("key_clips_rename"))
        a_rename.setEnabled(one)
        m.addSeparator()
        a_del = m.addAction(theme.icon("delete"), "Delete" + ("" if one else f" {len(paths)} items") + k("key_clips_delete"))
        m.aboutToShow.connect(lambda: theme.round_popup(m))
        got = m.exec(self.grid.viewport().mapToGlobal(pos))
        if got is a_open:
            self.open(item.path)
        elif got is a_folder:
            show_in_folder(item.path)
        elif got is a_copy:
            self._copy(paths)
        elif got is a_join:
            self._join(joinable)
        elif got is a_fade:
            self._join(joinable, fade=0.5)
        elif got in save_acts:
            self._save_each(saveable, save_acts[got])
        elif got is a_star:
            for p in paths:
                self.library.set_star(p, not item.starred)
        elif got is a_rename:
            self._rename(item.path)
        elif got is a_del:
            self.delete(paths)

    # ---------------------------------------------------------------- joining
    def _joinable(self, paths: list[str]) -> list:
        """The chosen videos (not screenshots, sound or GIFs), oldest first: the order they were made in."""
        items = [self.library.get(p) for p in paths]
        items = [i for i in items if i is not None and i.kind not in ("screenshot", "audio") and i.ext != ".gif"]
        return sorted(items, key=lambda i: i.created)

    def _join(self, items: list, fade: float = 0.0):
        if len(items) < 2 or self.joiner.busy:
            return
        self._joining = len(items)
        self.count.setText(f"Joining {len(items)} videos…")
        self.joiner.start_join(items, exporter.join_path(items[0].path), fade)

    # ---------------------------------------------------------------- saving several at once
    def _saveable(self, paths: list[str]) -> list:
        items = [self.library.get(p) for p in paths]
        return [i for i in items if i is not None and i.kind != "screenshot" and i.ext != ".gif" and i.duration > 0]

    def _batch_job(self, it, preset: str) -> exporter.Job:
        """The whole clip, saved the way chosen last in the editor (its own shape and speed: as it is)."""
        s = self.s
        titles = edit_titles(it)
        sound = "t:0" if preset == "audio" and len(titles) > 1 else "all"
        edit = edits.Edit(loud=bool(s["export_loud"]), fade=float(s["export_fade"] or 0.0),
                          fade_picture=bool(s["export_fade_picture"]), codec=s["export_codec"] or "h264",
                          short=int(s["export_short"] or 0), fps=int(s["export_fps"] or 0))
        return exporter.Job(it.path, 0.0, it.duration, preset, int(s["export_mb"] or 20), sound, titles,
                            it.width, it.height, it.fps or 60.0, target=s["export_target"] or "discord",
                            gif_width=int(s["gif_width"] or 480), gif_fps=int(s["gif_fps"] or 15), hdr=bool(it.hdr),
                            audio_format=s["export_audio_format"] or "mp3", edit=edit)

    def _save_each(self, items: list, preset: str):
        if not items or self.batch.busy or self._batch:
            return
        if preset != "audio":
            items = [i for i in items if i.kind != "audio"]
            if not items:
                self.notify("Sound files have no picture: choose Sound only for them.", "warn")
                return
        jobs, skipped = [], []
        for it in items:
            job = self._batch_job(it, preset)
            if preset not in ("copy", "audio") and isinstance(exporter.plan(job), str):
                skipped.append(it.title)            # too long for the size limit
            else:
                jobs.append(job)
        if skipped:
            self.notify(f"{len(skipped)} {'is' if len(skipped) == 1 else 'are'} too long to fit "
                        f"{exporter.TARGET.get(self.s['export_target'], exporter.TARGETS[0]).name}'s size: "
                        "open it to save a shorter part.", "warn")
        if not jobs:
            return
        self._batch, self._batch_n, self._batch_saved, self._batch_failed = jobs, len(jobs), [], 0
        self._batch_next()

    def _batch_next(self):
        if not self._batch:
            saved, failed = self._batch_saved, self._batch_failed
            self._batch_n = 0
            self.refresh()
            if saved:
                first = saved[0]
                self.notify(f"Saved {len(saved)} file{'s' if len(saved) != 1 else ''}"
                            + (f"; {failed} couldn't be saved" if failed else "") + ".",
                            "good" if not failed else "warn", "Show", lambda: show_in_folder(first))
            elif failed:
                self.notify("They couldn't be saved.", "bad")
            return
        job = self._batch.pop(0)
        self._batch_progress(0.0)
        self.batch.start(job)

    def _batch_progress(self, f: float):
        if self._batch_n:
            k = self._batch_n - len(self._batch)
            self.count.setText(f"Saving {k} of {self._batch_n}…  {int(f * 100)} %")

    def _batch_one(self, ok: bool, path: str, msg: str):
        if ok:
            for p in (self.batch.saved or [path]):
                self._batch_saved.append(p)
                self.library.add(p)
        elif msg != "Cancelled.":
            self._batch_failed += 1
        else:
            self._batch.clear()
        self._batch_next()

    def _join_progress(self, f: float):
        if self._joining:
            self.count.setText(f"Joining {self._joining} videos…  {int(f * 100)} %")

    def _joined(self, ok: bool, path: str, how: str):
        self._joining = 0
        self.refresh()
        if ok:
            self.library.add(path)
            self.notify(f"Joined into one video, {how}.", "good", "Open", lambda: self.open(path))
        else:
            self.notify(f"They couldn't be joined. {how}".strip(), "bad")

    def _copy(self, paths: list[str]):
        if paths:
            copy_file(paths)
            self.notify(("Copied" if len(paths) == 1 else f"{len(paths)} files copied") + ". Paste in a chat or a folder.", "good")

    def _rename_selected(self):
        paths = self.grid.paths()
        if len(paths) == 1:
            self._rename(paths[0])

    def _rename(self, path: str):
        d = RenameDialog(self.window(), path)
        if d.exec() and d.new_path:
            if rename_file(self.library, path, d.new_path):
                self.library.scan()
            else:
                self.notify("It couldn't be renamed. Is it open in another program?", "bad")

    def delete(self, paths: list[str]):
        """Gone from the list at once; to the Recycle Bin a few seconds later, unless Undo is pressed."""
        if not paths:
            return
        if self.stack.currentWidget() is self.editor and self.editor.item and self.editor.item.path in paths:
            self.show_grid()
        now = time.monotonic()
        batch = list(paths)
        for p in batch:
            self.pending[p] = now
        self.refresh()
        what = "1 item deleted" if len(batch) == 1 else f"{len(batch)} items deleted"
        self.notify(what, "info", "Undo", lambda: self._undo(batch))
        self._flush_timer.start()

    def _undo(self, batch: list[str]):
        for p in batch:
            self.pending.pop(p, None)
        self.refresh()

    def flush_deletes(self):
        from PySide6.QtCore import QFile
        failed = 0
        for p in list(self.pending):
            ok = QFile.moveToTrash(p)
            ok = ok[0] if isinstance(ok, tuple) else ok
            if ok:
                side = p + ".json"
                if os.path.exists(side):
                    try:
                        os.remove(side)
                    except OSError:
                        pass
                self.library.remove(p)
            else:
                failed += 1
            self.pending.pop(p, None)
        if failed:
            self.notify(f"{failed} item{'s' if failed != 1 else ''} couldn't be deleted. Is it open in another program?", "bad")
            self.library.scan()

    def shutdown(self):
        self.flush_deletes()
        self.joiner.cancel()
        self._batch.clear()
        self.batch.cancel()
        self.editor.shutdown()
