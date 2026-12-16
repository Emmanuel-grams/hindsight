"""Clicks and keys, for tutorials (Settings › Video › Show clicks, Show keys): a ring where you click, and the keys you
press in a corner, in recordings of a screen or a part of one.

They're small windows of their own on top of everything, which Windows draws on the screen like any other (on the
graphics card), so the screen's capture has them; they take no clicks and never take the focus. The mouse's buttons
and the keys are read by asking Windows their state 60 times a second (no hook into the input, so games' input is
never held up), only while capture runs and one of them is on."""
from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes

from PySide6.QtCore import QObject, QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetrics, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import eg_theme as theme
from . import hotkeys, sources
from .i18n import tr

_u = ctypes.windll.user32
_u.GetAsyncKeyState.argtypes = [ctypes.c_int]
_u.GetAsyncKeyState.restype = ctypes.c_short
_u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]

BUTTONS = {0x01: "left", 0x02: "right", 0x04: "middle"}
MODS = [(0x11, "Ctrl"), (0x12, "Alt"), (0x10, "Shift"), (0x5B, "Win"), (0x5C, "Win")]
RING_MS = 450
KEYS_SHOWN_S = 2.0          # the keys stay this long after the last one
TYPED_MOST = 24             # letters typed in a row shown at most (the oldest go)


def _flags() -> Qt.WindowType:
    return (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool |
            Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)


class _Ring(QWidget):
    """One click: a ring that widens and fades."""
    SIZE = 72

    def __init__(self):
        super().__init__(None, _flags())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.colour = QColor(255, 122, 61)
        self.started = 0.0
        self._t = QTimer(self, interval=16, timeout=self._step)

    def play(self, at: QPoint, colour: QColor):
        self.colour = colour
        self.move(at.x() - self.SIZE // 2, at.y() - self.SIZE // 2)
        self.started = time.monotonic()
        self.show()
        self.raise_()
        self._t.start()
        self.update()

    @property
    def busy(self) -> bool:
        return self._t.isActive()

    def _step(self):
        if time.monotonic() - self.started > RING_MS / 1000:
            self._t.stop()
            self.hide()
        else:
            self.update()

    def paintEvent(self, e):
        t = min(1.0, (time.monotonic() - self.started) / (RING_MS / 1000))
        ease = 1 - (1 - t) ** 3
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = 10 + (self.SIZE / 2 - 6 - 10) * ease
        c = QColor(self.colour)
        c.setAlphaF(0.95 * (1 - t))
        p.setPen(QPen(c, 4))
        fill = QColor(self.colour)
        fill.setAlphaF(0.30 * (1 - t))
        p.setBrush(fill)
        p.drawEllipse(QRectF(self.SIZE / 2 - r, self.SIZE / 2 - r, 2 * r, 2 * r))


class _Keys(QWidget):
    """The keys pressed lately, as keycaps in a corner."""

    def __init__(self):
        super().__init__(None, _flags())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.lines: list[str] = []
        self.font_ = theme.font("Subtitle")
        self.font_.setPixelSize(22)

    def show_lines(self, lines: list[str], area, corner: str):
        """area: the screen's rectangle (Qt's pixels) to put it in."""
        self.lines = lines[-3:]
        fm = QFontMetrics(self.font_)
        w = max(fm.horizontalAdvance(t) for t in self.lines) + 40
        h = len(self.lines) * 44 + 8
        m = 24
        x = area.left() + m if corner.endswith("l") else area.right() - w - m
        y = area.top() + m if corner.startswith("t") else area.bottom() - h - m
        self.setGeometry(int(x), int(y), int(w), int(h))
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(self.font_)
        fm = p.fontMetrics()
        y = 4
        n = len(self.lines)
        for i, t in enumerate(self.lines):
            w = fm.horizontalAdvance(t) + 32
            box = QRectF(0, y, w, 38)
            fade = 0.55 + 0.45 * (i + 1) / n                  # the newest strongest
            p.setPen(QPen(QColor(255, 255, 255, int(60 * fade)), 1))
            p.setBrush(QColor(20, 20, 23, int(225 * fade)))
            p.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
            p.setPen(QColor(255, 255, 255, int(255 * fade)))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, t)
            y += 44


class ClicksAndKeys(QObject):
    def __init__(self, settings, engine, parent=None):
        super().__init__(parent)
        self.s, self.engine = settings, engine
        self.rings = [_Ring() for _ in range(4)]
        self.keys = _Keys()
        self._down: set[int] = set()
        self._entries: list[str] = []
        self._typing = False                    # the last entry is letters typed in a row
        self._last_key = 0.0
        self._tick = 0
        self._fg = 0                            # the window in front, as last looked at (twice a second)
        self._vks = [vk for vk in list(hotkeys._KEYS) + list(hotkeys._OEM) if vk not in hotkeys.MODIFIER_KEYS]
        self._timer = QTimer(self, interval=16, timeout=self._poll)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        engine.stateChanged.connect(self.update_state)
        settings.changed.connect(lambda k: k in ("show_clicks", "show_keys", "source") and self.update_state())
        self.update_state()

    def _wanted(self) -> bool:
        s = self.s
        return bool(s["show_clicks"] or s["show_keys"]) and self.engine.session is not None and \
            s["source"] in ("screen", "region", "screens")

    def update_state(self):
        on = self._wanted()
        if on and not self._timer.isActive():
            self._down = {vk for vk in list(BUTTONS) + self._vks if _u.GetAsyncKeyState(vk) & 0x8000}
            self._timer.start()
        elif not on and self._timer.isActive():
            self._timer.stop()
            self.keys.hide()
            self._entries.clear()

    # ---------------------------------------------------------------- reading the input
    def _poll(self):
        self._tick += 1
        if self._tick % 30 == 0:
            self._look_in_front()
        if self.s["show_clicks"]:
            for vk, which in BUTTONS.items():
                down = bool(_u.GetAsyncKeyState(vk) & 0x8000)
                if down and vk not in self._down:
                    self._down.add(vk)
                    self._click(which)
                elif not down:
                    self._down.discard(vk)
        if self.s["show_keys"] and self._tick % 2 == 0:            # 30 times a second is plenty for keys
            mods = [name for vk, name in MODS if _u.GetAsyncKeyState(vk) & 0x8000]
            mods = list(dict.fromkeys(mods))
            for vk in self._vks:
                state = _u.GetAsyncKeyState(vk)
                down = bool(state & 0x8000)
                if (down or state & 1) and vk not in self._down:   # down now, or pressed and let go since
                    self._key(vk, mods)
                if down:
                    self._down.add(vk)
                else:
                    self._down.discard(vk)
        if self.keys.isVisible() and time.monotonic() - self._last_key > KEYS_SHOWN_S:
            self.keys.hide()
            self._entries.clear()
            self._typing = False

    def _look_in_front(self):
        """A program in front that runs as administrator: Windows doesn't let Hindsight read the keys and clicks
        pressed in it (unless Hindsight runs as administrator too), so none would be shown. Said once a run for each."""
        fg = sources.foreground_hwnd()
        if fg == self._fg:
            return
        self._fg = fg
        if fg and sources.above_us(fg):
            name = os.path.splitext(os.path.basename(sources.exe_of(fg)))[0]
            self.engine._tell_once(
                "above:" + name.lower(),
                tr("Keys and clicks can't be shown while {program} is in front: it runs as administrator, and Windows "
                   "keeps its keys and clicks from programs that don't. Run Hindsight as administrator to show them.",
                   program=name or tr("that program")), "info")

    def _click(self, which: str):
        pt = wintypes.POINT()
        if not _u.GetCursorPos(ctypes.byref(pt)):
            return
        at = _to_qt(pt.x, pt.y)
        k = theme.tokens()
        colour = {"left": k.accent, "right": k.info, "middle": k.good}[which]
        ring = next((r for r in self.rings if not r.busy), self.rings[0])
        ring.play(at, colour)

    def _key(self, vk: int, mods: list[str]):
        name = hotkeys.key_name(vk)
        if not name:
            return
        plain = not any(m in ("Ctrl", "Alt", "Win") for m in mods)
        letter = plain and (len(name) == 1 or name == "Space")
        if letter:
            ch = " " if name == "Space" else (name if "Shift" in mods else name.lower())
            if self._typing and self._entries:
                self._entries[-1] = (self._entries[-1] + ch)[-TYPED_MOST:]
            else:
                self._entries.append(ch)
            self._typing = True
        else:
            self._entries.append(" + ".join(mods + [name]))
            self._typing = False
        self._entries = self._entries[-3:]
        self._last_key = time.monotonic()
        shown = [e.replace(" ", "␣") if e.strip() == "" else e for e in self._entries]
        self.keys.show_lines(shown, self._area(), self.s["keys_corner"] or "bl")

    def _area(self):
        """Where the keys go: in the part of the screen recorded, or on the captured screen (the pointer's, with
        every screen)."""
        s = self.s
        if s["source"] == "region":
            r = self.engine.region()
            if r is not None:
                m, left, top, w, h = r
                a = _to_qt(m.x + left, m.y + top)
                b = _to_qt(m.x + left + w - 1, m.y + top + h - 1)
                return QRect(a, b)
        if s["source"] == "screen":
            from . import sources
            mons = sources.monitors()
            if mons:
                m = mons[min(int(s["monitor"]), len(mons) - 1)]
                scr = QGuiApplication.screenAt(_to_qt(m.x + m.width // 2, m.y + m.height // 2))
                if scr is not None:
                    return scr.geometry()
        pt = wintypes.POINT()
        _u.GetCursorPos(ctypes.byref(pt))
        scr = QGuiApplication.screenAt(_to_qt(pt.x, pt.y)) or QGuiApplication.primaryScreen()
        return scr.geometry()

    def close(self):
        self._timer.stop()
        for w in [*self.rings, self.keys]:
            w.close()


def _to_qt(x: int, y: int) -> QPoint:
    """Windows' pixels to Qt's. Each screen has its own scale, about its top left corner, which Qt keeps in Windows'
    pixels."""
    for scr in QGuiApplication.screens():
        g, r = scr.geometry(), scr.devicePixelRatio()
        ox, oy = g.x(), g.y()
        if ox <= x < ox + round(g.width() * r) and oy <= y < oy + round(g.height() * r):
            return QPoint(g.x() + round((x - ox) / r), g.y() + round((y - oy) / r))
    return QPoint(x, y)
