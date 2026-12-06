"""Small parts of the clip editor: each track's sound shape (with its silenced parts), a section that folds, and the
dialog that moves a track in time."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QSlider, QSpinBox, QVBoxLayout,
                               QWidget)

from . import eg_theme as theme
from .widgets import button
from .i18n import tr


def hatch(p: QPainter, r: QRectF, color: QColor, step: float = 7.0):
    """Thin diagonal lines over a part: left out, or silenced."""
    p.save()
    p.setClipRect(r)
    p.setPen(QPen(color, 1))
    x = r.left() - r.height()
    while x < r.right():
        p.drawLine(QPointF(x, r.bottom()), QPointF(x + r.height(), r.top()))
        x += step
    p.restore()


class TrackShape(QWidget):
    """One track's loudness over the whole clip, small: the parts left out and the part outside the part to save
    shaded, a silenced part hatched, a part turned up or down tinted, and where the clip is. A click goes there.
    Drawn once into a picture; while the clip plays only the playhead is drawn again."""
    seek = Signal(float)

    def __init__(self, title: str):
        super().__init__()
        self.setFixedHeight(22)
        self.setMinimumWidth(80)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tr("{title} over the whole clip: click to go there", title=title))
        self.peaks: list[float] = []            # 0…1 every step
        self.step = 0.05
        self.duration = 0.0
        self.pos = 0.0
        self.a, self.b = 0.0, 0.0
        self.dropped: list[tuple[float, float]] = []
        self.parts: list[tuple[float, float, float]] = []
        self.off = False
        self.shift = 0.0                        # where its sound starts in the clip (music starts later)
        self._cache: QPixmap | None = None
        theme.notifier.changed.connect(self._dirty)

    def _dirty(self):
        self._cache = None
        self.update()

    def set_levels(self, rows: list, step: float):
        """rows: (left peak, right peak, …) in dB every step seconds."""
        self.step = step
        self.peaks = [min(1.0, max(0.0, (max(r[0], r[1]) + 60) / 60)) for r in rows]
        self._dirty()

    def set_parts(self, parts: list):
        self.parts = parts
        self._dirty()

    def set_off(self, off: bool):
        if off != self.off:
            self.off = off
            self._dirty()

    def set_shift(self, shift: float):
        if abs(shift - self.shift) > 1e-6:
            self.shift = shift
            self._dirty()

    def set_span(self, duration: float, a: float, b: float, dropped: list):
        if (duration, a, b, dropped) != (self.duration, self.a, self.b, self.dropped):
            self.duration, self.a, self.b, self.dropped = duration, a, b, list(dropped)
            self._dirty()

    def set_pos(self, t: float):
        if abs(t - self.pos) > 1e-4:
            old = self._x(self.pos)
            self.pos = t
            x = self._x(t)
            self.update(int(min(old, x)) - 3, 0, int(abs(x - old)) + 7, self.height())

    def _x(self, t: float) -> float:
        return (t / self.duration * self.width()) if self.duration else 0.0

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.duration:
            self.seek.emit(max(0.0, min(self.duration, e.position().x() / max(1, self.width()) * self.duration)))

    def resizeEvent(self, e):
        self._cache = None
        super().resizeEvent(e)

    def _draw(self) -> QPixmap:
        k = theme.tokens()
        dpr = self.devicePixelRatioF()
        pm = QPixmap(int(self.width() * dpr), int(self.height() * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0, 0, self.width(), self.height()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(r, 4, 4)
        p.setClipPath(path)
        p.fillRect(r, k.field)
        mid = r.center().y()
        if self.peaks and self.duration:
            cols = int(r.width())
            n = len(self.peaks)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.alpha(k.text2, 0.35 if self.off else 0.8))
            for cx in range(0, cols, 2):
                t0 = cx / cols * self.duration
                t1 = (cx + 2) / cols * self.duration
                if t0 < self.shift:
                    continue
                i0 = int((t0 - self.shift) / self.step)
                i1 = max(i0 + 1, int((t1 - self.shift) / self.step))
                if i0 >= n:
                    break
                v = max(self.peaks[i0:min(i1, n)] or [0.0])
                gain = 1.0
                for a, b, g in self.parts:
                    if a <= t0 <= b:
                        gain = g
                h = max(1.0, min(1.0, v * (gain ** 0.5)) * (r.height() - 4))
                p.drawRect(QRectF(r.left() + cx, mid - h / 2, 1.2, h))
        for a, b, g in self.parts:              # silenced: hatched; turned up or down: tinted
            pr = QRectF(self._x(a), r.top(), max(2.0, self._x(b) - self._x(a)), r.height())
            if g <= 0:
                p.fillRect(pr, theme.alpha(k.bad, 0.10))
                hatch(p, pr, theme.alpha(k.bad, 0.45), 6)
            else:
                p.fillRect(pr, theme.alpha(k.accent if g > 1 else k.info, 0.16))
        shade = QColor(0, 0, 0, 140) if k.dark else QColor(255, 255, 255, 160)
        if self.duration:
            p.fillRect(QRectF(r.left(), r.top(), self._x(self.a) - r.left(), r.height()), shade)
            p.fillRect(QRectF(self._x(self.b), r.top(), r.right() - self._x(self.b), r.height()), shade)
            for a, b in self.dropped:
                p.fillRect(QRectF(self._x(a), r.top(), self._x(b) - self._x(a), r.height()), shade)
        p.setClipping(False)
        p.setPen(QPen(k.line, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, 4, 4)
        p.end()
        return pm

    def paintEvent(self, e):
        if self._cache is None or self._cache.deviceIndependentSize().toSize() != self.size():
            self._cache = self._draw()
        p = QPainter(self)
        p.drawPixmap(0, 0, self._cache)
        if self.duration:
            x = self._x(self.pos)
            p.setPen(QPen(theme.tokens().text, 1.2))
            p.drawLine(QPointF(x, 1), QPointF(x, self.height() - 1))


class Fold(QWidget):
    """A section with a header that shows or hides what's under it, and the state kept in a setting."""
    toggled = Signal(bool)

    def __init__(self, title: str, settings=None, key: str = "", open_: bool = False):
        super().__init__()
        self.s, self.key = settings, key
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.head = button(title, "ghost", "down")
        self.head.setStyleSheet("QToolButton, QPushButton { padding-left: 0; }")
        self.head.clicked.connect(lambda: self.set_open(not self.is_open))
        lay.addWidget(self.head, 0, Qt.AlignmentFlag.AlignLeft)
        self.body = QWidget()
        self.lay = QVBoxLayout(self.body)
        self.lay.setContentsMargins(0, 0, 0, 4)
        self.lay.setSpacing(8)
        lay.addWidget(self.body)
        self.is_open = bool(settings[key]) if settings is not None and key else open_
        self._show()

    def set_open(self, on: bool):
        self.is_open = on
        if self.s is not None and self.key:
            self.s.set(self.key, on)
        self._show()
        self.toggled.emit(on)

    def _show(self):
        self.body.setVisible(self.is_open)
        theme.set_button_icon(self.head, "down" if self.is_open else "right")


def labelled(label: str, w: QWidget, width: int = 70) -> QWidget:
    """A control with its name before it, as in the editor's Picture section."""
    box = QWidget()
    row = QHBoxLayout(box)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(8)
    lab = theme.label(label, "Body", "dim")
    lab.setFixedWidth(width)
    row.addWidget(lab)
    row.addWidget(w, 1)
    box.label = lab
    return box


class OffsetDialog(QDialog):
    """A track a little early or late: moved by up to a second, heard as it's moved."""
    moved = Signal(float)

    def __init__(self, parent, title: str, seconds: float, toggle=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Move {title} in time", title=title))
        self.setModal(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        text = theme.label(tr("If {title} is heard before or after the picture (a Bluetooth headset is often late), move it until they match. You hear it as you move it.", title=title), "Body", "dim")
        text.setWordWrap(True)
        text.setMaximumWidth(380)
        lay.addWidget(text)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(theme.label(tr("Earlier"), "Caption", "dim"))
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(-1000, 1000)
        self.slider.setSingleStep(10)
        self.slider.setPageStep(50)
        self.slider.setValue(int(round(seconds * 1000)))
        self.slider.setAccessibleName(tr("Move in time, in milliseconds"))
        row.addWidget(self.slider, 1)
        row.addWidget(theme.label(tr("Later"), "Caption", "dim"))
        lay.addLayout(row)
        srow = QHBoxLayout()
        self.spin = QSpinBox()
        self.spin.setRange(-1000, 1000)
        self.spin.setSingleStep(10)
        self.spin.setSuffix(" ms")
        self.spin.setValue(self.slider.value())
        self.spin.setAccessibleName(tr("Milliseconds: less than 0 is earlier"))
        self.what = QLabel("")
        self.what.setProperty("role", "dim")
        srow.addWidget(self.spin)
        srow.addWidget(self.what, 1)
        if toggle is not None:                  # play the clip from here, to hear the difference
            self.play_btn = button(tr("Play or pause"), "ghost", "play")
            self.play_btn.setToolTip(tr("Play or pause the clip, to hear it as it's moved"))
            self.play_btn.clicked.connect(toggle)
            srow.addWidget(self.play_btn)
        lay.addLayout(srow)
        box = QDialogButtonBox()
        self.reset_btn = box.addButton(tr("As recorded"), QDialogButtonBox.ButtonRole.ResetRole)
        ok = box.addButton(tr("Done"), QDialogButtonBox.ButtonRole.AcceptRole)
        ok.setDefault(True)
        box.addButton(tr("Cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        self.reset_btn.clicked.connect(lambda: self.slider.setValue(0))
        lay.addWidget(box)
        self.slider.valueChanged.connect(self._slid)
        self.spin.valueChanged.connect(lambda v: self.slider.value() != v and self.slider.setValue(v))
        self._slid(self.slider.value())

    def _slid(self, v: int):
        if self.spin.value() != v:
            self.spin.setValue(v)
        self.what.setText(tr("as recorded") if v == 0 else f"{abs(v)} ms {'later' if v > 0 else 'earlier'}")
        self.moved.emit(v / 1000)

    @property
    def seconds(self) -> float:
        return self.slider.value() / 1000
