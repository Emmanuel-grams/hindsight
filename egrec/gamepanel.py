"""A panel over the game, on one key (Alt+F11): save a clip, record, take a screenshot, the microphone, instant replay,
the last clip and the frame-rate counter, without leaving the game for Hindsight's window.

It opens on the screen the game is on and takes the keyboard while it's open (1 to 7 choose, the arrows move, Esc or
the key again closes it), then gives the game its keyboard back. Clicking elsewhere closes it too. Like the corner
note, it's left out of every capture, so it never ends up in a clip. A game in exclusive full screen may minimise when
it opens: most games today use borderless full screen, where it simply shows over them."""
from __future__ import annotations

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QVBoxLayout, QWidget

from . import eg_theme as theme
from . import hotkeys
from .overlay import WDA_EXCLUDEFROMCAPTURE
from .i18n import tr

TILE = QSize(112, 96)


def clock(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


class Tile(QAbstractButton):
    """A square button: a number to press for it, an icon (or a picture), what it does, and a line under that."""

    def __init__(self, number: int, glyph: str, title: str):
        super().__init__()
        self.number, self.glyph = number, glyph
        self.setText(title)
        self.sub = ""
        self.picture = None                     # the last clip's picture, in place of the icon
        self.setFixedSize(TILE)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)
        self.hovered = False
        self.on = False

    def set_state(self, title: str, sub: str = "", glyph: str | None = None, on: bool = False, enabled: bool = True):
        self.setText(title)
        self.setAccessibleName(title)
        self.setAccessibleDescription(sub)
        self.sub = sub
        if glyph:
            self.glyph = glyph
        self.on = on
        self.setEnabled(enabled)
        self.update()

    def enterEvent(self, e):
        self.hovered = True
        self.update()

    def leaveEvent(self, e):
        self.hovered = False
        self.update()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return
        super().keyPressEvent(e)

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        on = self.on
        enabled = self.isEnabled()
        if self.isDown():
            bg = theme.alpha(k.text, .10)
        elif on:
            bg = k.accentSoft
        elif self.hovered and enabled:
            bg = theme.alpha(k.text, .07)
        else:
            bg = theme.alpha(k.text, .035)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, 10, 10)
        if self.hasFocus():
            p.setPen(QPen(k.accent, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 9, 9)
        dim = k.text3 if not enabled else None
        # the number to press
        p.setFont(theme.font("Caption"))
        p.setPen(dim or k.text2)
        p.drawText(QRectF(r.left() + 8, r.top() + 5, 16, 16), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop),
                   str(self.number))
        # the icon or the picture
        if self.picture is not None and not self.picture.isNull():
            pr = QRectF(r.center().x() - 34, r.top() + 12, 68, 38)
            path = QPainterPath()
            path.addRoundedRect(pr, 5, 5)
            p.save()
            p.setClipPath(path)
            pm = self.picture
            src = QRectF(pm.rect())
            scale = max(pr.width() / src.width(), pr.height() / src.height())
            w, h = pr.width() / scale, pr.height() / scale
            p.drawPixmap(pr, pm, QRectF(src.center().x() - w / 2, src.center().y() - h / 2, w, h))
            p.restore()
            if not enabled:
                p.fillPath(path, theme.alpha(k.raised, .6))
        else:
            tint = "dim" if not enabled else ("accent" if on else "auto")
            theme.icon(self.glyph, tint).paint(p, QRectF(r.center().x() - 13, r.top() + 18, 26, 26).toRect())
        # what it does, and a line under it
        p.setFont(theme.font("Strong"))
        p.setPen(dim or (k.accentText if on else k.text))
        title = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, int(r.width() - 12))
        p.drawText(QRectF(r.left() + 6, r.top() + 54, r.width() - 12, 18), int(Qt.AlignmentFlag.AlignCenter), title)
        if self.sub:
            p.setFont(theme.font("Caption"))
            p.setPen(dim or k.text2)
            sub = p.fontMetrics().elidedText(self.sub, Qt.TextElideMode.ElideRight, int(r.width() - 12))
            p.drawText(QRectF(r.left() + 6, r.top() + 72, r.width() - 12, 16), int(Qt.AlignmentFlag.AlignCenter), sub)


class GamePanel(QWidget):
    """The panel. The window (MainWindow) does what its tiles ask, as its keys do."""
    closed = Signal()

    def __init__(self, window):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.win = window
        self.engine, self.s, self.library = window.engine, window.s, window.library
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle(tr("Hindsight"))
        self.setAccessibleName(tr("Hindsight"))
        self._prev = 0                          # the window in front before it opened (the game): given back on closing
        lay = QVBoxLayout(self)
        m = theme.SHADOW
        lay.setContentsMargins(16 + m, 12 + m, 16 + m, 14 + m)
        lay.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.status = theme.label("", "Strong")
        head.addWidget(self.status, 1)
        self.hint = theme.label("", "Caption", "dim")
        head.addWidget(self.hint)
        lay.addLayout(head)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.t_save = Tile(1, "replay", tr("Save clip"))
        self.t_record = Tile(2, "record", tr("Record"))
        self.t_shot = Tile(3, "camera", tr("Screenshot"))
        self.t_mic = Tile(4, "mic", tr("Microphone"))
        self.t_replay = Tile(5, "replay", tr("Instant replay"))
        self.t_last = Tile(6, "film", tr("Last clip"))
        self.t_fps = Tile(7, "speed", tr("Frame rate"))
        self.tiles = [self.t_save, self.t_record, self.t_shot, self.t_mic, self.t_replay, self.t_last, self.t_fps]
        for t in self.tiles:
            row.addWidget(t)
        lay.addLayout(row)
        self.t_save.clicked.connect(lambda: self._then_back("save"))
        self.t_record.clicked.connect(lambda: self._then_back("record"))
        self.t_shot.clicked.connect(lambda: self._then_back("screenshot"))
        self.t_mic.clicked.connect(lambda: self._toggle("mute"))
        self.t_replay.clicked.connect(lambda: self._toggle("replay"))
        self.t_fps.clicked.connect(lambda: self._toggle("fps"))
        self.t_last.clicked.connect(self._open_last)
        self._tick = QTimer(self, interval=1000, timeout=self.refresh)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._move = QPropertyAnimation(self, b"pos", self)
        self.engine.stateChanged.connect(lambda: self.isVisible() and self.refresh())
        self.s.changed.connect(lambda k: self.isVisible() and self.refresh())

    # ---------------------------------------------------------------- what it shows
    def refresh(self):
        e, s = self.engine, self.s
        on = bool(e.replay_active)
        length = clock(float(s["replay_seconds"]))
        if e.recording:
            self.status.setText(tr("Recording · {clock}", clock=clock(e.recorded_seconds())) + (tr(" · paused") if e.paused else ""))
        elif on:
            self.status.setText(tr("Instant replay is on · the last {length}", length=length))
        else:
            self.status.setText(tr("Instant replay is off"))
        keys = hotkeys.tip(s, "hotkey_panel") if s["hotkey_panel"] else ""
        self.hint.setText(tr("1 to 7 to choose · Esc closes") + (f" · {keys}" if keys else ""))
        self.t_save.set_state(tr("Save clip"), tr("The last {length}", length=length) if on else tr("Replay is off"), enabled=on)
        if e.recording:
            self.t_record.set_state(tr("Stop"), clock(e.recorded_seconds()), "stop", on=True)
        else:
            self.t_record.set_state(tr("Record"), self._keys("hotkey_record"), "record")
        self.t_shot.set_state(tr("Screenshot"), self._keys("hotkey_screenshot"))
        if not s["mic"]:
            self.t_mic.set_state(tr("Microphone"), tr("Not in use"), "mic_off", enabled=False)
        elif s["mic_muted"]:
            self.t_mic.set_state(tr("Mic is off"), tr("Turn it on"), "mic_off")
        else:
            self.t_mic.set_state(tr("Mic is on"), tr("Turn it off"), "mic", on=True)
        self.t_replay.set_state(tr("Instant replay"), tr("On") if on else tr("Off"), "replay", on=on)
        last = self.library.latest(1)
        if last:
            self.t_last.picture = last[0].icon().pixmap(192, 108)
            self.t_last.set_state(tr("Last clip"), last[0].when_text(), "film")
        else:
            self.t_last.picture = None
            self.t_last.set_state(tr("Last clip"), tr("None yet"), "film", enabled=False)
        self.t_fps.set_state(tr("Frame rate"), tr("Shown") if s["fps_counter"] else tr("Hidden"), "speed", on=bool(s["fps_counter"]))

    def _keys(self, key: str) -> str:
        return hotkeys.tip(self.s, key) if self.s[key] else ""

    # ---------------------------------------------------------------- opening and closing
    def toggle(self):
        if self.isVisible():
            self.close_panel()
        else:
            self.open_panel()

    def open_panel(self):
        user32 = ctypes.windll.user32
        fg = int(user32.GetForegroundWindow() or 0)
        self._prev = fg if fg and fg != int(self.winId()) else 0
        self.refresh()
        self.adjustSize()
        scr = self._screen_of(self._prev) or QGuiApplication.screenAt(QCursor.pos()) or \
            QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        end = QPoint(g.center().x() - self.width() // 2, g.top() + int(g.height() * 0.12) - theme.SHADOW)
        self.setWindowOpacity(0.0 if theme.animations_allowed() else 1.0)
        self.move(end + QPoint(0, -10) if theme.animations_allowed() else end)
        self.show()
        try:
            user32.SetWindowDisplayAffinity(ctypes.c_void_p(int(self.winId())), WDA_EXCLUDEFROMCAPTURE)
        except (OSError, AttributeError):
            pass
        self.raise_()
        self.activateWindow()
        user32.SetForegroundWindow(int(self.winId()))
        self.t_save.setFocus() if self.t_save.isEnabled() else self.t_record.setFocus()
        self._tick.start()
        if theme.animations_allowed():
            for anim, a, b in ((self._fade, 0.0, 1.0), (self._move, self.pos(), end)):
                anim.stop()
                anim.setDuration(theme.FAST)
                anim.setEasingCurve(QEasingCurve(QEasingCurve.Type.OutCubic))
                anim.setStartValue(a)
                anim.setEndValue(b)
                anim.start()

    def close_panel(self, back: bool = True):
        """Gone at once (nothing waits for an animation); the game gets the keyboard back."""
        if not self.isVisible():
            return
        self._fade.stop()
        self._move.stop()
        self._tick.stop()
        self.hide()
        if back and self._prev:
            ctypes.windll.user32.SetForegroundWindow(self._prev)
        self.closed.emit()

    @staticmethod
    def _screen_of(hwnd: int):
        """The screen a window is on (most of it)."""
        if not hwnd:
            return None

        class MONITORINFOEX(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]

        user32 = ctypes.windll.user32
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        mon = user32.MonitorFromWindow(wintypes.HWND(hwnd), 2)          # MONITOR_DEFAULTTONEAREST
        info = MONITORINFOEX()
        info.cbSize = ctypes.sizeof(MONITORINFOEX)
        if not mon or not user32.GetMonitorInfoW(wintypes.HMONITOR(mon), ctypes.byref(info)):
            return None
        return next((s for s in QGuiApplication.screens() if s.name() == info.szDevice), None)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == e.Type.ActivationChange and self.isVisible() and not self.isActiveWindow():
            QTimer.singleShot(0, lambda: self.isVisible() and not self.isActiveWindow() and self.close_panel(False))

    def keyPressEvent(self, e):
        key = e.key()
        if key == Qt.Key.Key_Escape:
            self.close_panel()
        elif Qt.Key.Key_1 <= key <= Qt.Key.Key_7:
            t = self.tiles[key - Qt.Key.Key_1]
            if t.isEnabled():
                t.click()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self._step(-1 if key == Qt.Key.Key_Left else 1)
        else:
            super().keyPressEvent(e)

    def _step(self, d: int):
        tiles = [t for t in self.tiles if t.isEnabled()]
        if not tiles:
            return
        cur = self.focusWidget()
        i = tiles.index(cur) if cur in tiles else -1
        tiles[(i + d) % len(tiles)].setFocus()

    # ---------------------------------------------------------------- what the tiles do
    def _then_back(self, name: str):
        """Close, the game in front again, then do it (a screenshot is of the game)."""
        self.close_panel()
        QTimer.singleShot(120, lambda: self.win._hotkey(name))

    def _toggle(self, name: str):
        """Switched here, and shown switched (the panel stays open)."""
        self.win._hotkey(name)
        self.refresh()

    def _open_last(self):
        last = self.library.latest(1)
        if not last:
            return
        self.close_panel(back=False)
        self.win.bring_up()
        self.win.open_clip(last[0].path)

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(theme.SHADOW, theme.SHADOW, -theme.SHADOW, -theme.SHADOW)
        for i in range(theme.SHADOW, 0, -2):            # a soft shadow
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.alpha(k.shadow, 0.035 * (1 - i / theme.SHADOW) + 0.01))
            p.drawRoundedRect(r.adjusted(-i, -i + 3, i, i + 3), 12 + i, 12 + i)
        p.setBrush(k.raised)
        p.setPen(QPen(k.border, 1))
        p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), 12, 12)
