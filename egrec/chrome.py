"""No title bar: only the window's three buttons, at its top right, over the page.

The window stays a Windows window in every way but the drawing: Windows still resizes it at its edges, moves and snaps it
by its top band, shows Snap Layouts on the maximize button, animates minimizing and maximizing, and draws its shadow and
round corners. (The approach is Lyrelight's titlebar.py, cut down to a window that has no row at all.)

- WM_NCCALCSIZE: all of the window is the app's to draw;
- WM_NCHITTEST: the edges resize, the empty top band and the rail's empty space move the window, the maximize button is
  Windows' own kind of button (Snap Layouts appear only for that);
- WM_WINDOWPOSCHANGING: maximized, it covers exactly the monitor's work area.
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QEvent, QObject, QPoint, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QAbstractButton, QWidget
from shiboken6 import isValid

from . import eg_theme as theme
from .i18n import tr

WIDTH, HEIGHT = 46, 32                   # each window button, as Windows 11 has them
BAND = 32                                # the top band that moves the window
SIDE, TOP, CORNER = 5, 4, 14             # resizing: the edges inside the window, and how far a corner reaches

WM_WINDOWPOSCHANGING, WM_NCCALCSIZE, WM_NCHITTEST = 0x0046, 0x0083, 0x0084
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


class WINDOWPOS(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("after", wintypes.HWND), ("x", ctypes.c_int), ("y", ctypes.c_int),
                ("cx", ctypes.c_int), ("cy", ctypes.c_int), ("flags", wintypes.UINT)]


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
    _u.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
    _u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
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
        self.place()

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
            return 0
        if k == WM_WINDOWPOSCHANGING:
            self._maximized_fits(m.lParam)
            return None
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

    def _maximized_fits(self, lparam: int):
        if not _u.IsZoomed(self._hwnd):
            return
        wp = WINDOWPOS.from_address(lparam)
        now = wintypes.RECT()
        _u.GetWindowRect(self._hwnd, ctypes.byref(now))
        x, y = (now.left, now.top) if wp.flags & 0x2 else (wp.x, wp.y)
        cx, cy = (now.right - now.left, now.bottom - now.top) if wp.flags & 0x1 else (wp.cx, wp.cy)
        info = MONITORINFO(size=ctypes.sizeof(MONITORINFO))
        rect = wintypes.RECT(x, y, x + cx, y + cy)
        _u.GetMonitorInfoW(_u.MonitorFromRect(ctypes.byref(rect), 2), ctypes.byref(info))
        a = info.work
        if (x, y, cx, cy) != (a.left, a.top, a.right - a.left, a.bottom - a.top):
            wp.x, wp.y, wp.cx, wp.cy = a.left, a.top, a.right - a.left, a.bottom - a.top
            wp.flags = wp.flags & ~0x3 & 0xFFFFFFFF
