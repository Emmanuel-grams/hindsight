"""Over the clip editor's picture: the boxes that hide parts of it (drag one to move it, a corner to size it, click
one to choose it), the picture put on top and the controller's command history, where and as big as the save will
have them.

It only takes the mouse while the boxes are being placed (Hide parts open); otherwise clicks go to the player."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from . import eg_theme as theme

HANDLE = 10                 # a corner's grip, in pixels
MIN = 0.03                  # a box's smallest side, as a share of the picture


class PictureOverlay(QWidget):
    changed = Signal()                      # a box moved or sized (on letting go)
    chosen = Signal(int)                    # a box clicked: its number

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.aspect = 16 / 9                # the picture's shape as shown (cropped or not)
        self.boxes: list[list] = []         # [x, y, w, h, style], shares of the picture
        self.current = -1
        self.editing = False
        self.logo: QPixmap | None = None
        self.logo_where, self.logo_size, self.logo_opacity = "br", 0.15, 0.9
        self.inputs = None                  # the command history: (lines, kind, padview.Style, padview.Look)
        self._drag = None                   # (what: "move" | corner index, box number, start point, box as it was)
        self.set_editing(False)
        self.setGeometry(view.rect())
        view.installEventFilter(self)

    def eventFilter(self, obj, e):
        if obj is self.view and e.type() == e.Type.Resize:
            self.setGeometry(self.view.rect())
            self.raise_()
        return False

    # ---------------------------------------------------------------- what's shown
    def set_editing(self, on: bool):
        self.editing = on
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not on)
        self.update()

    def set_logo(self, pix: QPixmap | None, where: str = "br", size: float = 0.15, opacity: float = 0.9):
        self.logo, self.logo_where, self.logo_size, self.logo_opacity = pix, where, size, opacity
        self.update()

    def set_inputs(self, inputs):
        self.inputs = inputs
        self.update()

    def picture_rect(self) -> QRectF:
        """Where the picture is in the view (it keeps its shape: bars at the sides or above and below)."""
        w, h = max(1, self.width()), max(1, self.height())
        if self.aspect > w / h:
            ph = w / self.aspect
            return QRectF(0, (h - ph) / 2, w, ph)
        pw = h * self.aspect
        return QRectF((w - pw) / 2, 0, pw, h)

    def _box_rect(self, b) -> QRectF:
        r = self.picture_rect()
        return QRectF(r.left() + b[0] * r.width(), r.top() + b[1] * r.height(), b[2] * r.width(), b[3] * r.height())

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        k = theme.tokens()
        r = self.picture_rect()
        if self.logo is not None and not self.logo.isNull():
            lw = max(8.0, r.width() * self.logo_size)
            lh = lw * self.logo.height() / max(1, self.logo.width())
            m = min(r.width(), r.height()) * 0.04
            x = r.left() + m if self.logo_where in ("tl", "bl") else r.right() - m - lw
            y = r.top() + m if self.logo_where in ("tl", "tr") else r.bottom() - m - lh
            p.setOpacity(self.logo_opacity)
            p.drawPixmap(QRectF(x, y, lw, lh), self.logo, QRectF(self.logo.rect()))
            p.setOpacity(1.0)
        if self.inputs is not None:
            from . import padview
            lines, kind, st, look = self.inputs
            g = padview.geometry(r.width(), r.height(), st)
            p.save()
            padview.draw(p, r.left() + g["x"], r.top() + g["y"], g, lines, look, st, kind)
            p.restore()
        if not self.editing:
            return
        for i, b in enumerate(self.boxes):
            br = self._box_rect(b)
            sel = i == self.current
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(0, 0, 0, 160), 3))
            p.drawRect(br)
            pen = QPen(k.accent if sel else QColor(255, 255, 255, 220), 1.5)
            pen.setStyle(Qt.PenStyle.SolidLine if sel else Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawRect(br)
            if sel:
                p.setPen(QPen(QColor(0, 0, 0, 160), 1))
                p.setBrush(k.accent)
                for c in self._corners(br):
                    p.drawRect(QRectF(c.x() - HANDLE / 2, c.y() - HANDLE / 2, HANDLE, HANDLE))

    @staticmethod
    def _corners(br: QRectF) -> list[QPointF]:
        return [br.topLeft(), br.topRight(), br.bottomLeft(), br.bottomRight()]

    # ---------------------------------------------------------------- moving and sizing
    def _hit(self, pos: QPointF):
        """("corner", box, which) | ("move", box) | None, the chosen box first."""
        order = ([self.current] if 0 <= self.current < len(self.boxes) else []) + \
            [i for i in range(len(self.boxes) - 1, -1, -1) if i != self.current]
        for i in order:
            br = self._box_rect(self.boxes[i])
            if i == self.current:
                for c, pt in enumerate(self._corners(br)):
                    if abs(pos.x() - pt.x()) <= HANDLE and abs(pos.y() - pt.y()) <= HANDLE:
                        return ("corner", i, c)
            if br.contains(pos):
                return ("move", i)
        return None

    def mousePressEvent(self, e):
        hit = self._hit(e.position())
        if hit is None or e.button() != Qt.MouseButton.LeftButton:
            e.ignore()                                  # the player's: play or pause
            return
        i = hit[1]
        if i != self.current:
            self.current = i
            self.chosen.emit(i)
        self._drag = (hit[0] if hit[0] == "move" else hit[2], i, e.position(), list(self.boxes[i]))
        self.update()

    def mouseMoveEvent(self, e):
        if self._drag is None:
            hit = self._hit(e.position()) if self.editing else None
            if hit is None:
                self.unsetCursor()
            elif hit[0] == "move":
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.setCursor(Qt.CursorShape.SizeFDiagCursor if hit[2] in (0, 3) else Qt.CursorShape.SizeBDiagCursor)
            return
        what, i, start, was = self._drag
        r = self.picture_rect()
        dx = (e.position().x() - start.x()) / max(1.0, r.width())
        dy = (e.position().y() - start.y()) / max(1.0, r.height())
        x, y, w, h = was[:4]
        if what == "move":
            x = min(max(0.0, x + dx), 1 - w)
            y = min(max(0.0, y + dy), 1 - h)
        else:
            left, top, right, bottom = x, y, x + w, y + h
            if what in (0, 2):
                left = min(max(0.0, left + dx), right - MIN)
            else:
                right = max(min(1.0, right + dx), left + MIN)
            if what in (0, 1):
                top = min(max(0.0, top + dy), bottom - MIN)
            else:
                bottom = max(min(1.0, bottom + dy), top + MIN)
            x, y, w, h = left, top, right - left, bottom - top
        self.boxes[i][:4] = [x, y, w, h]
        self.update()

    def mouseReleaseEvent(self, e):
        if self._drag is not None:
            moved = self.boxes[self._drag[1]][:4] != self._drag[3][:4]
            self._drag = None
            if moved:
                self.changed.emit()
            return
        e.ignore()

    def keyPressEvent(self, e):
        e.ignore()

