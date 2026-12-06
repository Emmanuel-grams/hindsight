"""Settings › Camera › Place: a small picture of the recording with the camera in it, dragged anywhere (it snaps to the
corners and edges' middles) or moved with the arrow keys. Its size, shape and border are drawn as set."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from . import eg_theme as theme
from .i18n import tr

SNAP = 0.05          # this near a corner or an edge's middle, it goes there


class CamPlace(QWidget):
    moved = Signal(str, float, float)       # corner ("free" when put elsewhere), across, down (0..1)

    def __init__(self, s, parent=None):
        super().__init__(parent)
        self.s = s
        self.setFixedSize(256, 144)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(tr("The camera's place"))
        self.setToolTip(tr("Drag the camera where you want it. Arrow keys move it too (Shift: a little)."))
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.fx, self.fy = 1.0, 1.0
        self._grab: QPointF | None = None
        self._later = QTimer(self, singleShot=True, interval=700, timeout=self._emit)
        theme.notifier.changed.connect(self.update)
        self.read()

    def read(self):
        """Where the settings put it."""
        c = self.s["webcam_corner"] or "br"
        if c == "free":
            try:
                self.fx = max(0.0, min(1.0, float(self.s["webcam_x"])))
                self.fy = max(0.0, min(1.0, float(self.s["webcam_y"])))
            except (TypeError, ValueError):
                self.fx = self.fy = 1.0
        else:
            self.fx = 0.0 if c.endswith("l") else 1.0
            self.fy = 0.0 if c.startswith("t") else 1.0
        self.update()

    # ---------------------------------------------------------------- geometry
    def _picture(self) -> QRectF:
        return QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)

    def _box(self) -> QRectF:
        r = self._picture()
        h = r.height() * max(10, min(50, int(self.s["webcam_size"] or 25))) / 100
        shape = self.s["webcam_shape"]
        w = h if shape in ("square", "round") else h * 16 / 9
        b = r.height() * int(self.s["webcam_border"] or 0) / 1080
        w, h = w + 2 * b, h + 2 * b
        m = r.height() * 0.03
        return QRectF(r.x() + m + (r.width() - w - 2 * m) * self.fx, r.y() + m + (r.height() - h - 2 * m) * self.fy, w, h)

    def _room(self) -> tuple[float, float]:
        r, b = self._picture(), self._box()
        m = r.height() * 0.03
        return max(1.0, r.width() - b.width() - 2 * m), max(1.0, r.height() - b.height() - 2 * m)

    # ---------------------------------------------------------------- moving it
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            b = self._box()
            if not b.contains(e.position()):            # pressed beside it: it comes to the pointer
                rw, rh = self._room()
                self.fx = self.fx + (e.position().x() - b.center().x()) / rw
                self.fy = self.fy + (e.position().y() - b.center().y()) / rh
                self._clamp()
                b = self._box()
            self._grab = e.position() - b.topLeft()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()

    def mouseMoveEvent(self, e):
        if self._grab is None:
            return
        r = self._picture()
        m = r.height() * 0.03
        rw, rh = self._room()
        top_left = e.position() - self._grab
        self.fx = (top_left.x() - r.x() - m) / rw
        self.fy = (top_left.y() - r.y() - m) / rh
        self._clamp()
        self.update()

    def mouseReleaseEvent(self, e):
        if self._grab is not None:
            self._grab = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self._emit()

    def keyPressEvent(self, e):
        step = 0.01 if e.modifiers() & Qt.KeyboardModifier.ShiftModifier else 0.1
        k = e.key()
        if k == Qt.Key.Key_Left:
            self.fx -= step
        elif k == Qt.Key.Key_Right:
            self.fx += step
        elif k == Qt.Key.Key_Up:
            self.fy -= step
        elif k == Qt.Key.Key_Down:
            self.fy += step
        else:
            return super().keyPressEvent(e)
        self.fx, self.fy = max(0.0, min(1.0, self.fx)), max(0.0, min(1.0, self.fy))
        self.update()
        self._later.start()                         # taken once the keys rest (each change starts the capture again)

    def _clamp(self):
        def snap(v: float) -> float:
            v = max(0.0, min(1.0, v))
            for to in (0.0, 0.5, 1.0):
                if abs(v - to) < SNAP:
                    return to
            return v
        self.fx, self.fy = snap(self.fx), snap(self.fy)

    def _emit(self):
        self._later.stop()
        if self.fx in (0.0, 1.0) and self.fy in (0.0, 1.0):
            corner = ("t" if self.fy == 0.0 else "b") + ("l" if self.fx == 0.0 else "r")
        else:
            corner = "free"
        self.moved.emit(corner, round(self.fx, 4), round(self.fy, 4))

    # ---------------------------------------------------------------- drawing
    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self._picture()
        p.setPen(QPen(k.accent if self.hasFocus() else k.border, 2 if self.hasFocus() else 1))
        p.setBrush(k.editor)
        p.drawRoundedRect(r, 6, 6)
        # the picture's middle lines, faint, for the places it snaps to
        p.setPen(QPen(k.line, 1, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(r.center().x(), r.top() + 6), QPointF(r.center().x(), r.bottom() - 6))
        p.drawLine(QPointF(r.left() + 6, r.center().y()), QPointF(r.right() - 6, r.center().y()))
        b = self._box()
        shape = self.s["webcam_shape"]
        path = QPainterPath()
        if shape == "round":
            path.addEllipse(b)
        elif shape == "rounded":
            rr = b.height() * 0.12
            path.addRoundedRect(b, rr, rr)
        else:
            path.addRect(b)
        p.setPen(QPen(k.text if int(self.s["webcam_border"] or 0) else k.accent, 1.5))
        p.setBrush(k.accentSoft)
        p.drawPath(path)
        # a person in it: head and shoulders
        p.setClipPath(path)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(k.text2 if self._grab is None else k.accent)
        hd = b.height() * 0.28
        cx = b.center().x()
        p.drawEllipse(QRectF(cx - hd / 2, b.top() + b.height() * 0.22, hd, hd))
        sw = b.height() * 0.62
        p.drawEllipse(QRectF(cx - sw / 2, b.top() + b.height() * 0.58, sw, b.height() * 0.6))
