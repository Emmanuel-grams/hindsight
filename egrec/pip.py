"""Picture in picture: the preview in a small window of its own, on top of every app, left out of every capture.

It never takes the focus (a game in front stays in front, also while you move it), keeps the picture's shape when it
is resized, and opens where it was last time.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QCursor, QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QMenu, QVBoxLayout, QWidget

from . import eg_theme as theme
from .preview import Preview, PreviewView
from .i18n import tr

WDA_NONE, WDA_EXCLUDEFROMCAPTURE = 0x0, 0x11
EDGE = 8                                   # px of the border that resizes
SIZES = [(tr("Small"), 320), (tr("Medium"), 480), (tr("Large"), 720)]
OPACITY = [100, 85, 70, 50]

_u = ctypes.windll.user32
_u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
_u.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]


def leave_out_of_capture(widget: QWidget, on: bool = True) -> bool:
    """The window doesn't show up in screen captures: recordings, screenshots, screen sharing (Windows 10 2004+)."""
    try:
        return bool(_u.SetWindowDisplayAffinity(wintypes.HWND(int(widget.winId())), WDA_EXCLUDEFROMCAPTURE if on else WDA_NONE))
    except (OSError, AttributeError):
        return False


class _Sizing(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class PipWindow(QWidget):
    closed = Signal()
    openApp = Signal()

    def __init__(self, preview: Preview, engine, settings):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr("Hindsight · Picture in picture"))
        self.setMouseTracking(True)
        self.engine, self.s, self.preview = engine, settings, preview
        self.setMinimumSize(192, 108)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.view = PreviewView(preview, radius=0, parent=self)
        self.view.setMouseTracking(True)
        self.view.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(self.view)

        # the buttons show while the pointer is over the window
        self.bar = QWidget(self)
        self.bar.setObjectName("pipBar")
        self.bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.bar.setStyleSheet("QWidget#pipBar { background: rgba(0, 0, 0, 170); border-radius: 8px; }"
                               "QToolButton { color: white; }")
        bl = QHBoxLayout(self.bar)
        bl.setContentsMargins(4, 4, 4, 4)
        bl.setSpacing(2)
        self.open_btn = theme.icon_button("window", tr("Open Hindsight"), 14)
        self.open_btn.clicked.connect(self.openApp.emit)
        self.close_btn = theme.icon_button("close", tr("Close picture in picture"), 14)
        self.close_btn.clicked.connect(self.close)
        for b in (self.open_btn, self.close_btn):
            b.setFixedSize(28, 28)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            bl.addWidget(b)
        self.bar.adjustSize()
        self.bar.hide()
        self._hover = QTimer(self, interval=300, timeout=self._check_hover)

        self._top = QTimer(self, interval=2000, timeout=self._stay_on_top)
        self._clock = QTimer(self, interval=1000, timeout=self._update_badge)
        engine.stateChanged.connect(self._update_badge)
        settings.changed.connect(self._setting_changed)
        self._place()
        self.setWindowOpacity(int(settings["pip_opacity"]) / 100)
        self._update_badge()

    # ---------------------------------------------------------------- where and how big
    def _aspect(self) -> float:
        img = self.preview.image
        if not img.isNull():
            return img.width() / img.height()
        t = self.engine.capture_target()
        return t[2] / t[3] if t and t[3] else 16 / 9

    def _place(self):
        g = list(self.s["pip_geometry"] or [])
        if len(g) == 4:
            r = QRect(*[int(v) for v in g])
            if any(sc.availableGeometry().intersects(r.adjusted(40, 40, -40, -40)) for sc in QGuiApplication.screens()):
                self.setGeometry(r)
                return
        a = QGuiApplication.primaryScreen().availableGeometry()
        w = 480
        h = int(w / self._aspect())
        self.setGeometry(a.right() - w - 24, a.bottom() - h - 24, w, h)

    def _save_place(self):
        g = self.geometry()
        self.s.set("pip_geometry", [g.x(), g.y(), g.width(), g.height()])

    def set_width(self, w: int):
        g = self.geometry()
        h = int(w / self._aspect())
        right, bottom = g.right(), g.bottom()          # it grows towards the middle of the screen from its corner
        a = self.screen().availableGeometry()
        x = right - w + 1 if g.center().x() > a.center().x() else g.x()
        y = bottom - h + 1 if g.center().y() > a.center().y() else g.y()
        self.setGeometry(x, y, w, h)
        self._save_place()

    # ---------------------------------------------------------------- Windows
    def showEvent(self, e):
        super().showEvent(e)
        leave_out_of_capture(self)                     # always: the preview of the screen is never in a capture
        try:
            theme.round_popup(self)
        except (OSError, AttributeError):
            pass
        self._top.start()
        self._stay_on_top()

    def _stay_on_top(self):
        """Some programs (and games) put themselves on top too; this stays above them."""
        _u.SetWindowPos(wintypes.HWND(int(self.winId())), wintypes.HWND(-1), 0, 0, 0, 0,
                        0x0001 | 0x0002 | 0x0010 | 0x0200)      # NOSIZE | NOMOVE | NOACTIVATE | NOOWNERZORDER

    def nativeEvent(self, kind, message):
        """While it's resized by a border, the picture keeps its shape."""
        try:
            msg = wintypes.MSG.from_address(int(message))
        except (TypeError, ValueError):
            return False, 0
        if msg.message == 0x0214:                      # WM_SIZING
            r = _Sizing.from_address(msg.lParam)
            side = msg.wParam                           # 1 left, 2 right, 3 top, 6 bottom, 4/5/7/8 corners
            aspect = self._aspect()
            w, h = r.right - r.left, r.bottom - r.top
            if side in (3, 6):                          # top or bottom: the height leads
                w = int(h * aspect)
                r.right = r.left + w
            else:
                h = int(w / aspect)
                if side in (4, 5):                      # a top corner: the bottom stays
                    r.top = r.bottom - h
                else:
                    r.bottom = r.top + h
            return True, 1
        return False, 0

    # ---------------------------------------------------------------- the pointer
    def _edges(self, pos: QPoint) -> Qt.Edge:
        e = Qt.Edge(0)
        if pos.x() < EDGE:
            e |= Qt.Edge.LeftEdge
        elif pos.x() >= self.width() - EDGE:
            e |= Qt.Edge.RightEdge
        if pos.y() < EDGE:
            e |= Qt.Edge.TopEdge
        elif pos.y() >= self.height() - EDGE:
            e |= Qt.Edge.BottomEdge
        return e

    def mouseMoveEvent(self, e):
        edges = self._edges(e.position().toPoint())
        L, R, T, B = Qt.Edge.LeftEdge, Qt.Edge.RightEdge, Qt.Edge.TopEdge, Qt.Edge.BottomEdge
        if edges in (L | T, R | B):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif edges in (R | T, L | B):
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        elif edges in (L, R):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif edges in (T, B):
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        self._show_bar()

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        edges = self._edges(e.position().toPoint())
        handle = self.windowHandle()
        if edges:
            handle.startSystemResize(edges)
        else:
            handle.startSystemMove()
        QTimer.singleShot(0, self._save_place)

    def mouseReleaseEvent(self, e):
        self._save_place()

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.openApp.emit()

    def moveEvent(self, e):
        super().moveEvent(e)
        self._save_later()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.bar.move(self.width() - self.bar.width() - 8, 8)
        self._save_later()

    def _save_later(self):
        if not hasattr(self, "_saver"):
            self._saver = QTimer(self, singleShot=True, interval=400, timeout=self._save_place)
        self._saver.start()

    def enterEvent(self, e):
        self._show_bar()

    def _show_bar(self):
        self.bar.move(self.width() - self.bar.width() - 8, 8)
        self.bar.show()
        self.bar.raise_()
        self._hover.start()

    def _check_hover(self):
        if not self.geometry().contains(QCursor.pos()):
            self.bar.hide()
            self._hover.stop()

    def contextMenuEvent(self, e):
        m = QMenu(self)
        m.addAction(tr("Open Hindsight")).triggered.connect(self.openApp.emit)
        m.addSeparator()
        sizes = QActionGroup(m)
        for name, w in SIZES:
            a = QAction(name, m, checkable=True)
            a.setChecked(abs(self.width() - w) < 8)
            a.triggered.connect(lambda _=False, w=w: self.set_width(w))
            sizes.addAction(a)
            m.addAction(a)
        m.addSeparator()
        sub = m.addMenu(tr("See-through"))
        for pc in OPACITY:
            a = QAction(tr("Not at all") if pc == 100 else f"{100 - pc} %", sub, checkable=True)
            a.setChecked(int(self.s["pip_opacity"]) == pc)
            a.triggered.connect(lambda _=False, pc=pc: self.s.set("pip_opacity", pc))
            sub.addAction(a)
        m.addSeparator()
        m.addAction(tr("Close")).triggered.connect(self.close)
        m.aboutToShow.connect(lambda: theme.round_popup(m))
        leave_out_of_capture(m)
        m.exec(e.globalPos())

    # ---------------------------------------------------------------- what's going on
    def _update_badge(self):
        e = self.engine
        if e.recording:
            secs = int(e.recorded_seconds())
            mark = "❚❚" if e.paused else "●"
            self.view.badge = f"{mark}  {secs // 3600}:{secs // 60 % 60:02d}:{secs % 60:02d}" if secs >= 3600 else \
                f"{mark}  {secs // 60}:{secs % 60:02d}"
            self.view.badge_role = "warn" if e.paused else "bad"
            self._clock.start()
        elif e.replay_active:
            self.view.badge = tr("Replay on")
            self.view.badge_role = "good"
            self._clock.stop()
        else:
            self.view.badge = ""
            self._clock.stop()
        self.view.update()

    def _setting_changed(self, key: str):
        if key == "pip_opacity":
            self.setWindowOpacity(int(self.s["pip_opacity"]) / 100)

    def closeEvent(self, e):
        self._save_place()
        self.view.stop()
        self._top.stop()
        try:
            self.engine.stateChanged.disconnect(self._update_badge)
            self.s.changed.disconnect(self._setting_changed)
        except (RuntimeError, TypeError):
            pass
        self.closed.emit()
        super().closeEvent(e)
