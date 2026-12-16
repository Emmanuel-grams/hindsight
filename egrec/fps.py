"""The frame-rate counter: how many new pictures a second the window in front draws, in a corner of its screen.

It's counted the way a capture sees it: Windows Graphics Capture hands over a frame each time the window shows a new
one, so a small FFmpeg takes them at 16 × 16 pixels and says every half second how many it has had. That's the game's
real rate up to the screen's refresh (a game drawing 300 frames on a 144 Hz screen shows 144), and nothing at all over
a game in exclusive full screen (Windows doesn't let it be captured; then the counter shows a dash). The counter can't
be clicked and is left out of every capture, so it never ends up in a clip."""
from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import time
from ctypes import wintypes

from PySide6.QtCore import QObject, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QFontMetrics, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import children
from . import eg_theme as theme
from . import look, paths
from .overlay import WDA_EXCLUDEFROMCAPTURE

NOT_COUNTED = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Windows.UI.Core.CoreWindow",
               "TopLevelWindowForOverflowXamlIsland", "XamlExplorerHostIslandWindow"}
CORNERS = ("top_left", "top_right", "bottom_left", "bottom_right")


def _class_of(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(128)
    ctypes.windll.user32.GetClassNameW(wintypes.HWND(hwnd), buf, 128)
    return buf.value


def _pid_of(hwnd: int) -> int:
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return pid.value


def countable(hwnd: int) -> bool:
    """A window of another program that draws something of its own (not the desktop, the taskbar or Hindsight)."""
    u = ctypes.windll.user32
    return bool(hwnd) and bool(u.IsWindowVisible(wintypes.HWND(hwnd))) and not u.IsIconic(wintypes.HWND(hwnd)) and \
        _pid_of(hwnd) != os.getpid() and _class_of(hwnd) not in NOT_COUNTED


class Badge(QWidget):
    """"144 fps" in a corner: never takes the mouse or the keyboard, never in a capture."""

    def __init__(self):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint |
                         Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.text = "–"
        self.setFixedSize(92, 40)

    def set_fps(self, fps: float | None):
        text = "–" if fps is None else str(int(round(fps)))
        if text != self.text:
            self.text = text
            self.update()

    def place(self, screen, corner: str):
        g = screen.geometry()
        m = 12
        x = g.left() + m if "left" in corner else g.right() - self.width() - m + 1
        y = g.top() + m if "top" in corner else g.bottom() - self.height() - m + 1
        if self.pos() != QPoint(x, y):
            self.move(x, y)

    def showEvent(self, e):
        super().showEvent(e)
        try:
            ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.c_void_p(int(self.winId())), WDA_EXCLUDEFROMCAPTURE)
        except (OSError, AttributeError):
            pass

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        p.setPen(QPen(theme.alpha(k.border, .9), 1))
        p.setBrush(theme.alpha(k.raised, .88))
        p.drawRoundedRect(r, 8, 8)
        f = look.tabular("Subtitle")
        p.setFont(f)
        p.setPen(k.text)
        num_w = p.fontMetrics().horizontalAdvance(self.text)
        cap = theme.font("Caption")
        cap_w = QFontMetrics(cap).horizontalAdvance("fps")
        x = (self.width() - num_w - 5 - cap_w) / 2
        p.drawText(QRectF(x, 0, num_w + 1, self.height()), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                   self.text)
        p.setFont(cap)
        p.setPen(k.text2)
        p.drawText(QRectF(x + num_w + 5, 1, cap_w + 2, self.height()),
                   int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), "fps")


class FpsCounter(QObject):
    """Follows the window in front while the setting is on: an FFmpeg counting its frames, the badge showing them."""
    counted = Signal(int, float)        # (from the reading thread) which run, how many frames a second

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        self.hwnd = 0
        self.fps: float | None = None
        self.proc: subprocess.Popen | None = None
        self.run = 0                    # which FFmpeg the counts are from (an old one's late lines are left out)
        self.badge: Badge | None = None
        self._heard = 0.0               # when a count last came
        self._follow_timer = QTimer(self, interval=1000, timeout=self._follow)
        self.counted.connect(self._counted)
        settings.changed.connect(lambda k: k in ("fps_counter", "fps_corner") and self.update_state())
        self.update_state()

    # ---------------------------------------------------------------- on and off
    def update_state(self):
        if self.s["fps_counter"]:
            if not self._follow_timer.isActive():
                self._follow_timer.start()
                self._follow()
            elif self.badge is not None:
                self._place()
        else:
            self._follow_timer.stop()
            self._stop()
            self.hwnd = 0
            if self.badge is not None:
                self.badge.hide()

    def shutdown(self):
        self._follow_timer.stop()
        self._stop()
        if self.badge is not None:
            self.badge.close()

    # ---------------------------------------------------------------- the window in front
    def _follow(self):
        fg = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        if countable(fg) and fg != self.hwnd:
            self._count(fg)
        elif self.hwnd and not ctypes.windll.user32.IsWindow(wintypes.HWND(self.hwnd)):
            self._stop()                                    # it closed
            self.hwnd = 0
        if self.proc is not None and self.proc.poll() is not None:
            self._stop()                                    # FFmpeg ended (exclusive full screen, a window gone)
            self.hwnd = 0 if not countable(fg) else self.hwnd
        if self.badge is None:
            self.badge = Badge()
        if self._heard and time.monotonic() - self._heard > 2.0:
            self.fps = None                                 # no new frames in two seconds: a dash, not an old number
        self.badge.set_fps(self.fps)
        self._place()
        if not self.badge.isVisible():
            self.badge.show()

    def _place(self):
        scr = _screen_of(self.hwnd) or QGuiApplication.primaryScreen()
        corner = self.s["fps_corner"] if self.s["fps_corner"] in CORNERS else "top_left"
        self.badge.place(scr, corner)

    def _count(self, hwnd: int):
        self._stop()
        self.hwnd = hwnd
        self.run += 1
        self.fps, self._heard = None, time.monotonic()
        cmd = [paths.ffmpeg(), "-hide_banner", "-nostats", "-v", "error", "-filter_complex",
               f"gfxcapture=hwnd={hwnd}:max_framerate=1000:capture_cursor=0:capture_border=0:width=16:height=16",
               "-f", "null", "-", "-stats_period", "0.5", "-progress", "pipe:1"]
        try:
            self.proc = children.adopt(subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                        stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                                        errors="replace", creationflags=subprocess.CREATE_NO_WINDOW))
        except OSError:
            self.proc = None
            return
        threading.Thread(target=self._read, args=(self.proc, self.run), daemon=True, name="fps").start()

    def _read(self, proc: subprocess.Popen, run: int):
        last = None
        for line in proc.stdout:
            if not line.startswith("frame="):
                continue
            try:
                n = int(line[6:])
            except ValueError:
                continue
            t = time.perf_counter()
            if last is not None and t > last[0]:
                self.counted.emit(run, (n - last[1]) / (t - last[0]))
            last = (t, n)

    def _counted(self, run: int, fps: float):
        if run != self.run or not self.s["fps_counter"]:
            return
        self.fps = fps if self.fps is None else self.fps * 0.4 + fps * 0.6
        self._heard = time.monotonic()
        if self.badge is not None:
            self.badge.set_fps(self.fps)

    def _stop(self):
        p, self.proc = self.proc, None
        self.run += 1
        self.fps = None
        if p is not None and p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass


def _screen_of(hwnd: int):
    from .gamepanel import GamePanel
    return GamePanel._screen_of(hwnd)
