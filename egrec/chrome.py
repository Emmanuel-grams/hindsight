"""No title bar: only the window's three buttons, at its top right, over the page.

The window stays a Windows window in every way but the drawing: Windows still resizes it at its edges, moves and snaps it
by its top band, shows Snap Layouts on the maximize button, animates minimizing and maximizing, and draws its shadow and
round corners. (The approach is Lyrelight's titlebar.py, cut down to a window that has no row at all.)

- WM_NCCALCSIZE: all of the window is the app's to draw;
- WM_NCHITTEST: the edges resize, the empty top band and the rail's empty space move the window, the maximize button is
  Windows' own kind of button (Snap Layouts appear only for that);
- maximized: Windows puts the window where it puts framed ones, 8 px past every side of the screen (the bottom under
  the taskbar), whatever it's told (WM_GETMINMAXINFO and WM_WINDOWPOSCHANGING were tried: it moves it back). So
  WM_NCCALCSIZE keeps what's drawn inside the work area, and Qt is told the size that's drawn when it took the window's
  instead (after the editor's full screen): nothing is cut off at the edges.
- Qt makes the window again for the editor's first video: maximized then, it would lose its normal size and place, and
  come back from maximized as big as the screen; they're kept and given back.
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QEvent, QObject, QPoint, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import QAbstractButton, QWidget
from shiboken6 import isValid

from . import eg_theme as theme
from .i18n import tr

WIDTH, HEIGHT = 46, 32                   # each window button, as Windows 11 has them
BAND = 32                                # the top band that moves the window
SIDE, TOP, CORNER = 5, 4, 14             # resizing: the edges inside the window, and how far a corner reaches

WM_SIZE, WM_NCCALCSIZE, WM_NCHITTEST = 0x0005, 0x0083, 0x0084
SIZE_MAXIMIZED = 2
WM_NCMOUSEMOVE, WM_NCLBUTTONDOWN, WM_NCLBUTTONUP, WM_NCLBUTTONDBLCLK = 0x00A0, 0x00A1, 0x00A2, 0x00A3
WM_NCRBUTTONUP, WM_NCMOUSELEAVE, WM_SYSCOMMAND = 0x00A5, 0x02A2, 0x0112
HTCLIENT, HTCAPTION, HTMAXBUTTON = 1, 2, 9
HTLEFT, HTRIGHT, HTTOP, HTTOPLEFT, HTTOPRIGHT, HTBOTTOM, HTBOTTOMLEFT, HTBOTTOMRIGHT = 10, 11, 12, 13, 14, 15, 16, 17
SC_SIZE, SC_MOVE, SC_MINIMIZE, SC_MAXIMIZE, SC_CLOSE, SC_RESTORE = 0xF000, 0xF010, 0xF020, 0xF030, 0xF060, 0xF120
GWL_STYLE = -16
FRAME_STYLES = 0x00C00000 | 0x00040000 | 0x00080000 | 0x00020000 | 0x00010000
SWP_FLAGS = 0x1 | 0x2 | 0x4 | 0x10 | 0x20 | 0x200
TME_LEAVE, TME_NONCLIENT = 0x2, 0x10
LONG_PTR = ctypes.c_ssize_t


class MARGINS(ctypes.Structure):
    _fields_ = [("left", ctypes.c_int), ("right", ctypes.c_int), ("top", ctypes.c_int), ("bottom", ctypes.c_int)]


class NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [("rects", wintypes.RECT * 3), ("pos", ctypes.c_void_p)]


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("show", wintypes.UINT),
                ("min_position", wintypes.POINT), ("max_position", wintypes.POINT), ("normal", wintypes.RECT)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


class TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD), ("hwnd", wintypes.HWND), ("hover", wintypes.DWORD)]


if sys.platform == "win32":
    _u = ctypes.WinDLL("user32")
    _dwm = ctypes.WinDLL("dwmapi")
    _u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    _u.GetWindowLongPtrW.restype = LONG_PTR
    _u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, LONG_PTR]
    _u.SetWindowLongPtrW.restype = LONG_PTR
    _u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
    _u.IsZoomed.argtypes = [wintypes.HWND]
    _u.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    _u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _u.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
    _u.MonitorFromRect.restype = wintypes.HANDLE
    _u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    _u.MonitorFromWindow.restype = wintypes.HANDLE
    _u.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
    _u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _u.SendMessageW.restype = LONG_PTR
    _u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _u.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
    _u.SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
    _u.TrackMouseEvent.argtypes = [ctypes.POINTER(TRACKMOUSEEVENT)]
    _u.GetSystemMenu.argtypes = [wintypes.HWND, wintypes.BOOL]
    _u.GetSystemMenu.restype = wintypes.HANDLE
    _u.EnableMenuItem.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.UINT]
    _u.TrackPopupMenuEx.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
    _u.TrackPopupMenuEx.restype = wintypes.BOOL
    _dwm.DwmExtendFrameIntoClientArea.argtypes = [wintypes.HWND, ctypes.POINTER(MARGINS)]
    _dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]


def _words(lparam: int) -> tuple[int, int]:
    return ctypes.c_short(lparam & 0xFFFF).value, ctypes.c_short((lparam >> 16) & 0xFFFF).value


def edge(x: float, y: float, w: int, h: int) -> int:
    if y < TOP:
        return HTTOPLEFT if x < CORNER else HTTOPRIGHT if x >= w - CORNER else HTTOP
    if y >= h - SIDE:
        return HTBOTTOMLEFT if x < CORNER else HTBOTTOMRIGHT if x >= w - CORNER else HTBOTTOM
    if x < SIDE:
        return HTTOPLEFT if y < CORNER else HTBOTTOMLEFT if y >= h - CORNER else HTLEFT
    if x >= w - SIDE:
        return HTTOPRIGHT if y < CORNER else HTBOTTOMRIGHT if y >= h - CORNER else HTRIGHT
    return 0


class CaptionButton(QAbstractButton):
    """Minimize, maximize or close, drawn as Windows 11 draws them, in the theme's colours."""

    GLYPHS = {"min": "", "max": "", "restore": "", "close": ""}
    NAMES = {"min": tr("Minimize"), "max": tr("Maximize"), "restore": tr("Restore down"), "close": tr("Close")}

    def __init__(self, kind: str, parent: QWidget):
        super().__init__(parent)
        self.kind = self.shown = kind
        self.hot = self.down = False         # the maximize button's pointer, from Windows (Qt doesn't see it there)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self._name()

    def _name(self):
        name = self.NAMES[self.shown]
        self.setAccessibleName(name)
        if self.kind != "max":               # there Windows shows its Snap Layouts instead
            self.setToolTip(name)

    def show_as(self, kind: str):
        if kind != self.shown:
            self.shown = kind
            self._name()
            self.update()

    def set_pointer(self, hot: bool, down: bool):
        if (hot, down) != (self.hot, self.down):
            self.hot, self.down = hot, down
            self.update()

    def sizeHint(self):
        return QSize(WIDTH, HEIGHT)

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        lit, down = self.hot or self.underMouse(), self.down or self.isDown()
        glyph = QColor(k.text if self.window().isActiveWindow() else k.text3)
        if self.kind == "close" and (lit or down):
            p.fillRect(self.rect(), QColor(176, 39, 25) if down else QColor(196, 43, 28))    # Windows' own red
            glyph = QColor("#ffffff")
        elif lit or down:
            p.fillRect(self.rect(), k.pressed if down else k.hover)
        theme.paint_glyph(p, QRectF(self.rect()), self.GLYPHS[self.shown], glyph, 10)


class CaptionButtons(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.min, self.max, self.close = (CaptionButton(k, self) for k in ("min", "max", "close"))
        for i, b in enumerate((self.min, self.max, self.close)):
            b.setGeometry(i * WIDTH, 0, WIDTH, HEIGHT)
        self.resize(3 * WIDTH, HEIGHT)


class Chrome(QObject):
    """Takes Windows' title bar away. window: the main window, whose nativeEvent hands messages to native().
    drag_at(point in window coordinates) -> bool says where empty space can move the window."""

    def __init__(self, window, drag_at):
        super().__init__(window)
        self.w, self.drag_at = window, drag_at
        self.on = sys.platform == "win32"
        self.framed = False
        self._hwnd = 0
        self._normal = None                 # its size and place when last neither maximized nor full screen
        self.buttons = CaptionButtons(window)
        self.buttons.min.clicked.connect(window.showMinimized)
        self.buttons.max.clicked.connect(self.toggle_max)
        self.buttons.close.clicked.connect(window.close)
        window.installEventFilter(self)
        theme.notifier.changed.connect(self.buttons.update)

    def refresh(self):
        """After the window has its handle: Windows' frame styles back on a frameless window, its shadow kept."""
        if not self.on:
            return
        w = self.w
        hwnd = self._hwnd = int(w.winId())
        handle = w.windowHandle()
        if not handle.flags() & Qt.WindowType.FramelessWindowHint:
            handle.setFlags(handle.flags() | Qt.WindowType.FramelessWindowHint)
        style = _u.GetWindowLongPtrW(hwnd, GWL_STYLE)
        if style | FRAME_STYLES != style:
            _u.SetWindowLongPtrW(hwnd, GWL_STYLE, style | FRAME_STYLES)
        self.framed = True
        m = MARGINS(1, 1, 1, 1)                                   # 1 px of Windows' frame: its shadow and border
        _dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(m))
        self.colours()
        _u.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_FLAGS)
        self._keep_normal()
        self.place()
        self._settle()

    def colours(self):
        if not self._hwnd:
            return
        k = theme.tokens()
        dark = wintypes.DWORD(1 if k.dark else 0)
        _dwm.DwmSetWindowAttribute(self._hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))       # dark window menu
        ref = wintypes.DWORD(k.border.red() | k.border.green() << 8 | k.border.blue() << 16)
        _dwm.DwmSetWindowAttribute(self._hwnd, 34, ctypes.byref(ref), ctypes.sizeof(ref))        # border colour
        self.buttons.update()

    def place(self):
        b = self.buttons
        if self.w.isFullScreen():               # the clip editor's full screen: the picture alone
            b.hide()
            return
        b.move(self.w.width() - b.width(), 0)
        b.show()
        b.raise_()
        b.max.show_as("restore" if self.w.isMaximized() else "max")

    def eventFilter(self, o, e):
        if not isValid(self.w):
            return False
        t = e.type()
        if o is self.w:
            if t in (QEvent.Type.Resize, QEvent.Type.WindowStateChange):
                self.place()
            if t in (QEvent.Type.Resize, QEvent.Type.Move) and self.framed and not self._zoomed()                     and not self.w.isFullScreen() and not self.w.isMinimized():
                self._normal = self.w.geometry()
            if t == QEvent.Type.WindowStateChange:
                QTimer.singleShot(0, self._settle)
            elif t == QEvent.Type.ActivationChange:
                for b in (self.buttons.min, self.buttons.max, self.buttons.close):
                    b.update()
            elif t == QEvent.Type.WinIdChange and self.framed:
                # Qt made the window again: the first video view (the editor's) turns on OpenGL drawing for the whole
                # window. The frame styles went with the old one, and edges measured against its handle put every
                # point on the right edge (a click anywhere only resized). Until it's set up again, Qt handles it.
                self.framed = False
                QTimer.singleShot(0, self.refresh)
        return False

    def toggle_max(self):
        hwnd = int(self.w.winId())
        _u.PostMessageW(hwnd, WM_SYSCOMMAND, SC_RESTORE if _u.IsZoomed(hwnd) else SC_MAXIMIZE, 0)

    def system_menu(self, x: int, y: int):
        hwnd = int(self.w.winId())
        menu = _u.GetSystemMenu(hwnd, False)
        if not menu:
            return
        zoomed = bool(_u.IsZoomed(hwnd))
        for cmd, on in ((SC_RESTORE, zoomed), (SC_MOVE, not zoomed), (SC_SIZE, not zoomed), (SC_MINIMIZE, True),
                        (SC_MAXIMIZE, not zoomed), (SC_CLOSE, True)):
            _u.EnableMenuItem(menu, cmd, 0 if on else 1)
        cmd = _u.TrackPopupMenuEx(menu, 0x0100 | 0x0002, x, y, hwnd, None)
        if cmd:
            _u.PostMessageW(hwnd, WM_SYSCOMMAND, cmd, 0)

    def native(self, address: int) -> int | None:
        if not self.framed:
            return None
        m = wintypes.MSG.from_address(address)
        k = m.message
        if k == WM_NCHITTEST:
            return self._hit(m.lParam)
        if k == WM_NCCALCSIZE:
            if m.wParam:
                self._inside_work_area(m.lParam)
            return 0
        mx = self.buttons.max
        if k in (WM_NCLBUTTONDOWN, WM_NCLBUTTONDBLCLK) and m.wParam == HTMAXBUTTON:
            mx.set_pointer(True, True)
            return 0
        if k == WM_NCLBUTTONUP and m.wParam == HTMAXBUTTON:
            if mx.down:
                self.toggle_max()
            mx.set_pointer(True, False)
            return 0
        if k == WM_NCRBUTTONUP and m.wParam == HTCAPTION:
            self.system_menu(*_words(m.lParam))
            return 0
        if k == WM_NCMOUSEMOVE and m.wParam != HTMAXBUTTON or k == WM_NCMOUSELEAVE:
            mx.set_pointer(False, False)
        return None

    def _hit(self, lparam: int) -> int:
        if self.w.isFullScreen():               # nothing to move or resize by
            return HTCLIENT
        x, y = _words(lparam)
        pt = wintypes.POINT(x, y)
        _u.ScreenToClient(self._hwnd, ctypes.byref(pt))
        r = self.w.devicePixelRatioF()
        lx, ly = pt.x / r, pt.y / r
        if not _u.IsZoomed(self._hwnd):
            e = edge(lx, ly, self.w.width(), self.w.height())
            if e:
                self.buttons.max.set_pointer(False, False)
                return e
        p = QPoint(int(lx), int(ly))
        b, mx = self.buttons, self.buttons.max
        if b.geometry().contains(p):
            if mx.geometry().translated(b.pos()).contains(p):
                if not mx.hot:
                    tme = TRACKMOUSEEVENT(size=ctypes.sizeof(TRACKMOUSEEVENT), flags=TME_LEAVE | TME_NONCLIENT, hwnd=self._hwnd)
                    _u.TrackMouseEvent(ctypes.byref(tme))
                mx.set_pointer(True, mx.down)
                return HTMAXBUTTON
            mx.set_pointer(False, False)
            return HTCLIENT
        mx.set_pointer(False, False)
        return HTCAPTION if self.drag_at(p) else HTCLIENT

    def _zoomed(self) -> bool:
        return bool(self._hwnd) and bool(_u.IsZoomed(self._hwnd))

    def _work_area(self, rect):
        """The work area (the screen less the taskbar) of the monitor rect is most on."""
        info = MONITORINFO(size=ctypes.sizeof(MONITORINFO))
        mon = _u.MonitorFromRect(ctypes.byref(rect), 2)
        if not mon or not _u.GetMonitorInfoW(mon, ctypes.byref(info)):
            return None
        return info.work

    def _inside_work_area(self, lparam: int):
        """Maximized: the part that's drawn is never bigger than the work area, wherever Windows puts the window."""
        if not self._zoomed() or self.w.isFullScreen():
            return
        r = NCCALCSIZE_PARAMS.from_address(lparam).rects[0]
        work = self._work_area(wintypes.RECT(r.left, r.top, r.right, r.bottom))
        if work is None:
            return
        left, top = max(r.left, work.left), max(r.top, work.top)
        right, bottom = min(r.right, work.right), min(r.bottom, work.bottom)
        if right > left and bottom > top:
            r.left, r.top, r.right, r.bottom = left, top, right, bottom

    def _settle(self):
        """Maximized: Qt lays the window out at the size that's drawn. After some changes (the editor's full screen
        ending) Qt takes the size from where Windows put the window, 16 px more each way, and the right and bottom
        edges would be cut off; told the size again (as Windows tells it, WM_SIZE), it takes the right one."""
        if not self.framed or not isValid(self.w) or not self._zoomed() or self.w.isFullScreen():
            return
        c = wintypes.RECT()
        _u.GetClientRect(self._hwnd, ctypes.byref(c))
        r = self.w.devicePixelRatioF()
        if abs(round(self.w.width() * r) - c.right) > 1 or abs(round(self.w.height() * r) - c.bottom) > 1:
            _u.SendMessageW(self._hwnd, WM_SIZE, SIZE_MAXIMIZED, (c.bottom & 0xFFFF) << 16 | (c.right & 0xFFFF))

    def _keep_normal(self):
        """Made again while maximized (the editor's first video), the window would come back from maximized as big as
        the screen, its normal size and place lost: they're given back to Windows."""
        if not self._zoomed() or self._normal is None or not self._normal.isValid():
            return
        wp = WINDOWPLACEMENT(length=ctypes.sizeof(WINDOWPLACEMENT))
        if not _u.GetWindowPlacement(self._hwnd, ctypes.byref(wp)):
            return
        # to Windows' pixels: by the scale of the screen it was on, about that screen's top left (which Qt keeps as
        # Windows has it)
        g = self._normal
        scr = QGuiApplication.screenAt(g.center()) or self.w.screen()
        o, r = scr.geometry().topLeft(), scr.devicePixelRatio()
        x, y = round(o.x() + (g.x() - o.x()) * r), round(o.y() + (g.y() - o.y()) * r)
        w, h = round(g.width() * r), round(g.height() * r)
        info = MONITORINFO(size=ctypes.sizeof(MONITORINFO))
        dx = dy = 0
        if _u.GetMonitorInfoW(_u.MonitorFromRect(ctypes.byref(wintypes.RECT(x, y, x + w, y + h)), 2), ctypes.byref(info)):
            dx, dy = info.work.left - info.monitor.left, info.work.top - info.monitor.top   # from the work area's corner
        normal = (x - dx, y - dy, x - dx + w, y - dy + h)
        if (wp.normal.left, wp.normal.top, wp.normal.right, wp.normal.bottom) != normal:
            wp.normal = wintypes.RECT(*normal)
            _u.SetWindowPlacement(self._hwnd, ctypes.byref(wp))
