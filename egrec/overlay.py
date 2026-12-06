"""Telling the user something was saved while they play: a small note in the corner of the screen and a short chime.

The note never takes the keyboard or the mouse (it can't be clicked or focused) and is left out of every capture
(SetWindowDisplayAffinity), so it doesn't end up in the recordings it talks about. The chime is made once, quiet and
short, and played without waiting."""
from __future__ import annotations

import ctypes
import math
import struct
import winsound

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRectF, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from . import eg_theme as theme
from . import paths
from .i18n import tr

WDA_EXCLUDEFROMCAPTURE = 0x11
TITLES = {"clip": tr("Clip saved"), "recording": tr("Recording saved"), "screenshot": tr("Screenshot saved"),
          "mic_off": tr("Microphone off"), "mic_on": tr("Microphone on"), "paused": tr("Recording paused"), "resumed": tr("Recording again")}
GLYPHS = {"clip": "replay", "recording": "record", "screenshot": "camera", "mic_off": "mic_off", "mic_on": "mic",
          "paused": "pause", "resumed": "record"}


def chime_path() -> str:
    """Two soft notes (E6 then B6), 0.28 s, about -20 dBFS: made the first time it's needed."""
    p = paths.cache_dir() / "saved-chime.wav"
    if p.exists():
        return str(p)
    rate = 48000
    out = []
    for i in range(int(rate * .28)):
        t = i / rate
        v = 0.0
        for start, f in ((0.0, 1318.5), (0.07, 1975.5)):
            if t >= start:
                u = t - start
                env = min(1.0, u / 0.004) * math.exp(-u * 18)
                v += env * (math.sin(2 * math.pi * f * u) + 0.25 * math.sin(4 * math.pi * f * u))
        out.append(int(max(-1.0, min(1.0, v * 0.08)) * 32767))
    data = struct.pack(f"<{len(out)}h", *out)
    head = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) + \
        b"data" + struct.pack("<I", len(data))
    p.write_bytes(head + data)
    return str(p)


def play_chime():
    try:
        winsound.PlaySound(chime_path(), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except (RuntimeError, OSError):
        pass


class SavedNote(QWidget):
    """"Clip saved · 2:00" in the top-right corner of the screen, for a few seconds."""

    def __init__(self):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint |
                         Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16 + theme.SHADOW, 12 + theme.SHADOW, 20 + theme.SHADOW, 12 + theme.SHADOW)
        lay.setSpacing(12)
        self.icon = QLabel()
        self.icon.setFixedSize(24, 24)
        lay.addWidget(self.icon)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.title = theme.label("", "Strong")
        self.text = theme.label("", "Caption", "dim")
        col.addWidget(self.title)
        col.addWidget(self.text)
        lay.addLayout(col)
        self._hide = QTimer(self, singleShot=True, timeout=self._leave)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._move = QPropertyAnimation(self, b"pos", self)
        self._fade.finished.connect(self._faded)
        self._leaving = False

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
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(k.accent)
        p.drawRoundedRect(QRectF(r.left() + 1, r.top() + 14, 3, r.height() - 28), 1.5, 1.5)

    def show_saved(self, kind: str, detail: str, screen=None):
        self.title.setText(TITLES.get(kind, tr("Saved")))
        self.text.setText(detail)
        self.icon.setPixmap(theme.icon(GLYPHS.get(kind, "check"), "accent").pixmap(22, 22))
        self.adjustSize()
        scr = screen or QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        end = QPoint(g.right() - self.width() - 12 + theme.SHADOW, g.top() + 12 - theme.SHADOW)
        start = end + QPoint(0, -12)
        self._leaving = False
        self._fade.stop()
        self._move.stop()
        if not self.isVisible():
            self.setWindowOpacity(0.0)
            self.move(start)
            self.show()
            self._exclude_from_capture()
        if theme.animations_allowed():
            self._fade.setDuration(theme.NORMAL)
            self._fade.setEasingCurve(QEasingCurve(QEasingCurve.Type.OutCubic))
            self._fade.setStartValue(self.windowOpacity())
            self._fade.setEndValue(1.0)
            self._move.setDuration(theme.NORMAL)
            self._move.setEasingCurve(QEasingCurve(QEasingCurve.Type.OutCubic))
            self._move.setStartValue(self.pos())
            self._move.setEndValue(end)
            self._fade.start()
            self._move.start()
        else:
            self.setWindowOpacity(1.0)
            self.move(end)
        self._hide.start(2800)

    def _exclude_from_capture(self):
        try:
            ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.c_void_p(int(self.winId())), WDA_EXCLUDEFROMCAPTURE)
        except (OSError, AttributeError):
            pass

    def _leave(self):
        self._leaving = True
        if theme.animations_allowed():
            self._fade.stop()
            self._fade.setDuration(theme.FAST)
            self._fade.setEasingCurve(QEasingCurve(QEasingCurve.Type.InCubic))
            self._fade.setStartValue(self.windowOpacity())
            self._fade.setEndValue(0.0)
            self._fade.start()
        else:
            self.hide()

    def _faded(self):
        if self._leaving:
            self.hide()
