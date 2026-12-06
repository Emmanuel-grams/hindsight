"""A part of the screen (Capture page › Screen › A part of a screen…): every screen is veiled, and the part to record is
dragged out on one of them. The part can be moved by dragging inside it, drawn again by dragging outside it, and is
taken with Enter, a double-click or Use this part; Esc leaves it as it was.

The part is kept in Windows' pixels across the whole desktop ([x, y, width, height]); the engine finds its screen and
records only that part (ddagrab or Windows Graphics Capture crop it on the graphics card)."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QWidget

from . import eg_theme as theme
from .pip import leave_out_of_capture
from .widgets import accent_button, button
from .i18n import tr

LEAST = 64            # Windows' pixels, the smallest part


def _even(v: float) -> int:
    return int(v) // 2 * 2


class _Veil(QWidget):
    """One screen's veil, where the part is drawn."""
    done = Signal(object)          # the part in Windows' pixels (x, y, w, h), or None (left as it was)
    drawing = Signal(object)       # this veil has the part now: the others let theirs go

    def __init__(self, screen, current: QRect | None):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint |
                         Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.screen_ = screen
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.dpr = screen.devicePixelRatio()
        g = screen.geometry()
        self.origin = QPoint(round(g.x() * self.dpr), round(g.y() * self.dpr))     # its top left in Windows' pixels
        self.sel = QRectF()
        if current is not None and current.isValid():
            local = QRectF((current.x() - self.origin.x()) / self.dpr, (current.y() - self.origin.y()) / self.dpr,
                           current.width() / self.dpr, current.height() / self.dpr)
            if QRectF(self.rect()).contains(local.center()):
                self.sel = local
        self._start: QPointF | None = None
        self._move: QPointF | None = None
        # the buttons under the part
        self.bar = QWidget(self)
        self.bar.setObjectName("toast")
        bl = QHBoxLayout(self.bar)
        bl.setContentsMargins(8, 8, 8, 8)
        bl.setSpacing(8)
        self.use = accent_button(tr("Use this part"))
        self.use.clicked.connect(self._take)
        cancel = button(tr("Cancel"))
        cancel.clicked.connect(lambda: self.done.emit(None))
        bl.addWidget(self.use)
        bl.addWidget(cancel)
        self.bar.adjustSize()
        self._place_bar()

    def showEvent(self, e):
        super().showEvent(e)
        leave_out_of_capture(self)                      # not in instant replay while it's chosen

    # ---------------------------------------------------------------- the part
    def _physical(self) -> tuple[int, int, int, int] | None:
        r = self.sel.normalized()
        w, h = _even(r.width() * self.dpr), _even(r.height() * self.dpr)
        if w < LEAST or h < LEAST:
            return None
        return (self.origin.x() + round(r.x() * self.dpr), self.origin.y() + round(r.y() * self.dpr), w, h)

    def _take(self):
        p = self._physical()
        if p is not None:
            self.done.emit(p)

    def clear(self):
        self.sel = QRectF()
        self._place_bar()
        self.update()

    def _place_bar(self):
        r = self.sel.normalized()
        ok = self._physical() is not None and self._start is None and self._move is None
        self.bar.setVisible(ok)
        if not ok:
            return
        bw, bh = self.bar.width(), self.bar.height()
        x = min(max(8, r.center().x() - bw / 2), self.width() - bw - 8)
        y = r.bottom() + 12 if r.bottom() + 12 + bh < self.height() - 8 else max(8, r.top() - bh - 12)
        if r.top() - bh - 12 < 8 and r.bottom() + 12 + bh >= self.height() - 8:
            y = r.bottom() - bh - 12                     # the part fills the screen: inside it
        self.bar.move(int(x), int(y))

    # ---------------------------------------------------------------- the pointer and keys
    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self.drawing.emit(self)
        pos = e.position()
        if self.sel.normalized().contains(pos):
            self._move = pos - self.sel.normalized().topLeft()
            self.sel = self.sel.normalized()
        else:
            self._start = pos
            self.sel = QRectF(pos, pos)
        self._place_bar()
        self.update()

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._start is not None:
            self.sel = QRectF(self._start, pos)
        elif self._move is not None:
            r = QRectF(pos - self._move, self.sel.size())
            r.moveLeft(max(0.0, min(self.width() - r.width(), r.left())))
            r.moveTop(max(0.0, min(self.height() - r.height(), r.top())))
            self.sel = r
        else:
            inside = self.sel.normalized().contains(pos)
            self.setCursor(Qt.CursorShape.SizeAllCursor if inside else Qt.CursorShape.CrossCursor)
            return
        self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self._start = self._move = None
        if self._physical() is None:
            self.sel = QRectF()
        self._place_bar()
        self.update()

    def mouseDoubleClickEvent(self, e):
        if self.sel.normalized().contains(e.position()):
            self._take()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.done.emit(None)
        elif e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._take()
        else:
            super().keyPressEvent(e)

    # ---------------------------------------------------------------- drawing
    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.sel.normalized()
        veil = QPainterPath()
        veil.addRect(QRectF(self.rect()))
        if not r.isEmpty():
            hole = QPainterPath()
            hole.addRect(r)
            veil = veil.subtracted(hole)
        p.fillPath(veil, QColor(0, 0, 0, 120))
        if r.isEmpty():
            self._hint(p, k)
            return
        p.setPen(QPen(k.accent, 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(r.adjusted(-1, -1, 1, 1))
        phys = self._physical()
        text = f"{phys[2]} × {phys[3]}" if phys else tr("Too small")
        f = QFont(self.font())
        f.setPointSizeF(10)
        p.setFont(f)
        tw = p.fontMetrics().horizontalAdvance(text) + 16
        box = QRectF(r.left(), r.top() - 28 if r.top() > 32 else r.top() + 6, tw, 22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 170))
        p.drawRoundedRect(box, 5, 5)
        p.setPen(QColor(255, 255, 255))
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    def _hint(self, p: QPainter, k):
        if not self.geometry().contains(QCursor.pos()) and len(QGuiApplication.screens()) > 1:
            return                                      # said on the screen with the pointer only
        text = tr("Drag over the part of the screen to record.   Esc: cancel")
        f = QFont(self.font())
        f.setPointSizeF(11)
        p.setFont(f)
        tw = p.fontMetrics().horizontalAdvance(text) + 32
        box = QRectF((self.width() - tw) / 2, 40, tw, 40)
        p.setPen(QPen(k.border, 1))
        p.setBrush(k.raised)
        p.drawRoundedRect(box, 10, 10)
        p.setPen(k.text)
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)


class RegionChooser(QWidget):
    """A veil on every screen; chosen(part) once one is taken, or chosen(None)."""
    chosen = Signal(object)

    def __init__(self, current: list | None = None):
        super().__init__()
        cur = QRect(*[int(v) for v in current]) if current and len(current) == 4 else None
        self.veils = [_Veil(s, cur) for s in QGuiApplication.screens()]
        for v in self.veils:
            v.done.connect(self._done)
            v.drawing.connect(self._drawing)

    def start(self):
        under = QGuiApplication.screenAt(QCursor.pos())
        for v in self.veils:
            v.show()
            v.raise_()
        for v in self.veils:
            if v.screen_ is under:
                v.activateWindow()
                v.setFocus()

    def _drawing(self, veil):
        for v in self.veils:
            if v is not veil and not v.sel.isEmpty():
                v.clear()

    def _done(self, part):
        for v in self.veils:
            v.close()
        self.veils = []
        self.chosen.emit(list(part) if part else None)
