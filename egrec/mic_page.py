"""Microphone: how it sounds, measured without loss. A live meter and spectrum, a guided test (quiet, then talking) that
says in everyday words what is right and what to change, hearing yourself as you talk (as the microphone sends it, or
with its filters), and recording the voice exactly as the microphone sends it."""
from __future__ import annotations

import math
import os
import subprocess
import threading
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QProgressBar, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget)

from . import audio, filters, look
from .capture_page import VolumeControl
from .chrome import BAND
from . import eg_theme as theme
from .widgets import (PAGE_MOST, Badge, Combo, LevelMeter, PageWidth, RoundAction, Segmented, ToggleSwitch,
                      accent_button, button, card)
from .i18n import tr, trn

MODES = [
    (tr("Shared"), tr("What every app hears: Windows' format, with any sound effects Windows adds.")),
    (tr("Raw"), tr("Shared, but without Windows' effects (noise suppression, echo cancelling, boost): what the microphone itself sends.")),
    (tr("Exclusive"), tr("Hindsight alone uses the microphone, in its own format, bit for bit. Other apps can't hear it meanwhile.")),
]
QUIET, TALK = 3.0, 8.0
# hearing yourself: how much sound comes before it plays (ms). Windows sends it in 10 ms packets, so 15 keeps one in
# hand (10 keeps none, and gaps); one packet more after each gap, up to the most
HEAR_WAIT, HEAR_STEP, HEAR_WAIT_MOST = 15, 10, 60
GOOD, WARN, BAD, INFO = "good", "warn", "bad", "info"


def db(v: float) -> str:
    return "–∞" if v <= -150 else f"{v:.1f}"


# ---------------------------------------------------------------- drawings

class Spectrum(QWidget):
    """Level by frequency (log scale, 20 Hz – 20 kHz): one or two curves, filled under the first."""

    LOW = -110.0

    def __init__(self, height: int = 150):
        super().__init__()
        self.setMinimumHeight(height)
        self.curves: list[tuple[list[float], str]] = []    # (dB values over log frequency, role: accent | dim)
        self.fmin, self.fmax = 20.0, 20000.0
        self.marker: float | None = None                   # a frequency to point at (the bandwidth's edge)
        theme.notifier.changed.connect(self.update)

    def set_curves(self, curves, fmax: float = 20000.0):
        self.curves = [(c, r) for c, r in curves if c]
        self.fmax = fmax
        self.update()

    def _x(self, f: float, r: QRectF) -> float:
        return r.left() + math.log(f / self.fmin) / math.log(self.fmax / self.fmin) * r.width()

    def _y(self, v: float, r: QRectF) -> float:
        return r.top() + (max(self.LOW, min(0.0, v)) / self.LOW) * r.height()

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(32, 6, self.width() - 38, self.height() - 24)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(k.field)
        p.drawRoundedRect(r.adjusted(-4, -4, 4, 4), 6, 6)
        cap = theme.font("Caption")
        cap.setPixelSize(10)
        p.setFont(cap)
        for v in (-20, -40, -60, -80, -100):
            y = self._y(v, r)
            p.setPen(QPen(k.line, 1))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            p.setPen(k.text2)                  # numbers to read: 4.5:1 at least
            p.drawText(QRectF(0, y - 7, 28, 14), int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), str(v))
        fm = QFontMetrics(cap)
        last = -1e9
        for f, t in ((50, "50"), (100, "100"), (200, "200"), (500, "500"), (1000, "1k"), (2000, "2k"), (5000, "5k"),
                     (10000, "10k"), (20000, "20k")):
            if f > self.fmax:
                continue
            x = self._x(f, r)
            p.setPen(QPen(k.line, 1))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            w = fm.horizontalAdvance(t)
            left = min(x - w / 2, self.width() - w - 1)        # the last one stays inside the edge
            if left < last + 6:                                 # no label on top of another
                continue
            last = left + w
            p.setPen(k.text2)                  # numbers to read: 4.5:1 at least
            p.drawText(QRectF(left, r.bottom() + 4, w + 1, 14), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), t)
        for i, (vals, role) in enumerate(self.curves):
            n = len(vals)
            if n < 2:
                continue
            col = k.accent if role == "accent" else k.text3
            path = QPainterPath()
            for j, v in enumerate(vals):
                x = r.left() + j / (n - 1) * r.width()
                y = self._y(v, r)
                path.moveTo(x, y) if j == 0 else path.lineTo(x, y)
            if i == 0:
                fill = QPainterPath(path)
                fill.lineTo(r.right(), r.bottom())
                fill.lineTo(r.left(), r.bottom())
                fill.closeSubpath()
                g = QLinearGradient(0, r.top(), 0, r.bottom())
                g.setColorAt(0, theme.alpha(col, .35))
                g.setColorAt(1, theme.alpha(col, .02))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(g)
                p.drawPath(fill)
            p.setPen(QPen(col, 1.6 if i == 0 else 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        if self.marker and self.fmin < self.marker < self.fmax:
            x = self._x(self.marker, r)
            p.setPen(QPen(k.warn, 1.2, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))


class TakeView(QWidget):
    """The test take: its shape, the quiet part and the talking part marked, the playhead while it plays."""
    seek = Signal(float)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(84)
        self.lo: list[float] = []
        self.hi: list[float] = []
        self.seconds = 0.0
        self.quiet = (0.0, 0.0)
        self.talk = (0.0, 0.0)
        self.pos: float | None = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.notifier.changed.connect(self.update)

    def set_take(self, lo, hi, seconds, quiet, talk):
        self.lo, self.hi, self.seconds, self.quiet, self.talk = lo, hi, seconds, quiet, talk
        self.update()

    def mousePressEvent(self, e):
        if self.seconds:
            self.seek.emit(max(0.0, e.position().x() / max(1, self.width()) * self.seconds))

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0, 16, 0, 0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(k.field)
        p.drawRoundedRect(r, 6, 6)
        if not self.seconds:
            return
        cap = theme.font("Caption")
        p.setFont(cap)
        for (a, b), text, col in ((self.quiet, tr("Quiet"), k.text3), (self.talk, tr("Talking"), k.accent)):
            xa, xb = a / self.seconds * r.width(), b / self.seconds * r.width()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.alpha(col, .10))
            p.drawRect(QRectF(xa, r.top(), xb - xa, r.height()))
            p.setPen(k.text2)
            p.drawText(QRectF(xa + 2, 0, xb - xa, 14), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), text)
        n = len(self.hi)
        mid = r.center().y()
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(n):
            x = r.left() + i / n * r.width()
            lo, hi = self.lo[i], self.hi[i]
            t = i / n * self.seconds
            inside = self.talk[0] <= t <= self.talk[1]
            p.setBrush(theme.alpha(k.accent, .9) if inside else k.text3)
            top = mid - _height(hi) * (r.height() / 2 - 2)
            bot = mid + _height(lo) * (r.height() / 2 - 2)
            p.drawRect(QRectF(x, top, max(1.0, r.width() / n - .4), max(1.0, bot - top)))
        if self.pos is not None:
            x = r.left() + self.pos / self.seconds * r.width()
            p.setPen(QPen(k.text, 2))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))


def _height(v: float) -> float:
    """Waveform height 0…1 on a -60 … 0 dB scale: a quiet voice still shows, a loud one fills the height."""
    v = abs(v)
    return 0.0 if v < 1e-3 else min(1.0, (20 * math.log10(v) + 60) / 60)


class _Dot(QWidget):
    """The 8 px status dot of a tile, in the theme's colour for good / check / bad."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(8, 8)
        self.role = INFO

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush({GOOD: k.good, WARN: k.warn, BAD: k.bad}.get(self.role, k.text3))
        p.drawEllipse(QRectF(0, 0, 8, 8))


class Tile(QFrame):
    """One measurement: its name, the value, a dot that says good / check / bad, and one line of advice."""

    def __init__(self, name: str):
        super().__init__()
        self.setObjectName("tile")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.dot = _Dot()
        self.name = theme.label(name, "Caption", "dim")
        top.addWidget(self.dot)
        top.addWidget(self.name, 1)
        lay.addLayout(top)
        self.value = QLabel("")
        self.value.setFont(look.tabular("Subtitle"))
        lay.addWidget(self.value)
        self.note = theme.label("", "Caption", "dim")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        lay.addStretch(1)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.setMinimumWidth(120)
        self.role = INFO

    def set(self, value: str, role: str, note: str):
        self.value.setText(value)
        self.note.setText(note)
        self.role = role
        self.dot.role = role
        self.dot.update()
        self.setAccessibleName(f"{self.name.text()}: {value}. {note}")


# ---------------------------------------------------------------- what the numbers mean

def fmt_text(fmt) -> str:
    """(rate, channels, bits, float, valid bits) in words: "48 kHz · 24-bit · mono"."""
    rate, ch, bits, flt, valid = fmt
    b = tr("32-bit float") if flt else audio.bits_text(valid or bits)
    return tr("{value:g} kHz · {bits} · {ch}", value=rate / 1000, bits=b, ch=audio.channels_text(ch))


def edge(a: audio.Analysis) -> float:
    """Where the sound stops (0: it doesn't). The analysis finds the edge in steps of 1/6 octave and gives the step's
    lower end; the middle of the step is closer (checked with 8 and 16 kHz Bluetooth takes in tools/mic_check.py)."""
    return a.bandwidth * 1.06 if a.bandwidth > 0 else 0.0


def judge(a: audio.Analysis, channels: int, is_float: bool, own_bits: int) -> tuple[str, str, list, list[str]]:
    """(headline, role, [(tile name, value, role, note)], advice lines). own_bits: the microphone's own detail."""
    tiles, advice = [], []
    worst = GOOD

    def mark(role):
        nonlocal worst
        order = {GOOD: 0, INFO: 0, WARN: 1, BAD: 2}
        if order[role] > order[worst]:
            worst = role

    # how loud the voice is
    talk = a.talk_level
    if a.talk_share < 0.08 or talk <= -70:
        tiles.append((tr("Talking level"), tr("No voice"), BAD, tr("Nothing louder than the quiet part was heard.")))
        advice.append(tr("Check that this is the microphone you talk into, that it isn't muted, and that its gain isn't at "
                      "zero. Then test again."))
        mark(BAD)
        no_voice = True
    else:
        no_voice = False
        if talk < -40:
            role, note = BAD, tr("Much too quiet. Turn the microphone's gain up.")
            advice.append(tr("Your voice is very quiet. Turn up the gain on the microphone (or in Windows' sound settings), or move closer."))
        elif talk < -30:
            role, note = WARN, tr("A little quiet: -30 to -12 is best.")
            advice.append(tr("Your voice is a little quiet. Turn the gain up a bit, or move a little closer."))
        elif talk > -8:
            role, note = WARN, tr("Very loud: little room before it clips.")
            advice.append(tr("Your voice is very loud. Turn the gain down a little so loud moments don't clip."))
        else:
            role, note = GOOD, tr("Clear, with room to spare.")
        mark(role)
        tiles.append((tr("Talking level"), tr("{talk:.0f} dBFS", talk=talk), role, note))
    # the loudest moment
    tp = a.true_peak
    if a.clipped > 0 or tp > -0.3:
        role, note = BAD, trn("It clipped {n} time. That sounds harsh.", "It clipped {n} times. That sounds harsh.",
                                a.clip_events)
        advice.append(tr("The sound clipped (it went over the top). Turn the gain down until shouting stays below -3 dB."))
    elif tp > -3:
        role, note = WARN, tr("Close to the top. Shouting may clip.")
    else:
        role, note = GOOD, tr("Room to spare before it clips.")
    mark(role)
    tiles.append((tr("Loudest moment"), tr("{tp:.1f} dBTP", tp=tp) if tp > -150 else "–", role, note))
    # the background
    nf = a.noise
    if nf > -45:
        role, note = BAD, tr("Loud background: fans, traffic, hiss.")
        advice.append(tr("There's a lot of background sound. Move away from fans and computers, or have it taken out: "
                      "Settings › Sound › Take background noise out."))
    elif nf > -55:
        role, note = WARN, tr("Some background sound.")
    else:
        role, note = GOOD, tr("Quiet.") if nf < -65 else tr("Quiet enough.")
    mark(role)
    tiles.append((tr("Background"), tr("{db} dBFS", db=db(nf)), role, note))
    # voice over the background
    if not no_voice:
        snr = a.snr
        role = GOOD if snr >= 35 else WARN if snr >= 22 else BAD
        note = {GOOD: "Your voice stands well above the background.", WARN: "Your voice is clear, the background is heard.",
                BAD: "The background is almost as loud as your voice."}[role]
        if role == BAD:
            advice.append(tr("Your voice is hardly louder than the background. Get closer to the microphone and make the room quieter."))
        mark(role)
        tiles.append((tr("Voice over background"), tr("{snr:.0f} dB", snr=snr), role, note))
    # the brightest sound
    bw = edge(a)
    if bw > 0:
        if bw < 6000:
            role, note = BAD, tr("Sounds like a phone.")
            advice.append(tr("The sound stops at {value:.1f} kHz, so it sounds like a phone call. Bluetooth headsets do this while their microphone is on; a wired or USB microphone sounds much better.", value=bw / 1000))
        elif bw < 13000:
            role, note = WARN, tr("A little dull.")
            advice.append(tr("The sound stops at {value:.1f} kHz, so it sounds a little dull. Bluetooth headsets in call mode and some webcams do this; a wired or USB microphone sounds clearer.", value=bw / 1000))
        else:
            role, note = GOOD, tr("Full and clear.")
        mark(role)
        tiles.append((tr("Highest sound"), tr("{value:.1f} kHz", value=bw / 1000), role, note))
    elif not no_voice:
        tiles.append((tr("Highest sound"), tr("Full range"), GOOD, tr("Nothing cut off at the top.")))
    # hum
    if a.hum_hz > 0 and a.hum_db > -70:
        role, note = WARN, tr("A hum from the mains. Often a cable or a USB port.")
        advice.append(tr("There's a {hum_hz:.0f} Hz hum. Try another USB port or cable, or keep the cable away from power leads.", hum_hz=a.hum_hz))
        mark(WARN)
        tiles.append((tr("Hum"), tr("{hum_hz:.0f} Hz", hum_hz=a.hum_hz), role, note))
    else:
        tiles.append((tr("Hum"), tr("None"), GOOD, tr("No hum from the mains.")))
    # real detail
    bits = a.resolution
    if bits and own_bits:
        if bits > own_bits:
            role = INFO
            note = (tr("More than its own {own_bits} bits change: Windows adjusts the sound (volume or effects) on the way. Exclusive gets it untouched.", own_bits=own_bits))
        elif bits < own_bits:
            role, note = INFO, tr("It says {own_bits}-bit, but only {bits} bits change.", own_bits=own_bits, bits=bits)
        else:
            role = GOOD
            note = tr("All of its {own_bits}-bit detail arrives, unchanged", own_bits=own_bits) + (tr(" (as 32-bit float).") if is_float else ".")
        tiles.append((tr("Real detail"), f"{bits}-bit", role, note))
    # sides
    if channels >= 2:
        l, r = a.talk_rms
        if l > -100 and r < l - 30:
            tiles.append((tr("Left and right"), tr("Left only"), INFO, tr("Normal for many USB microphones.")))
        elif r > -100 and l < r - 30:
            tiles.append((tr("Left and right"), tr("Right only"), INFO, tr("Only the right side has sound.")))
        else:
            off = abs(l - r)
            role = GOOD if off < 3 else WARN
            tiles.append((tr("Left and right"), tr("{off:.1f} dB apart", off=off), role, tr("Even.") if role == GOOD else tr("One side is louder.")))
            mark(role)
    else:
        tiles.append((tr("Left and right"), tr("Mono"), GOOD, tr("One channel, as most microphones.")))
    if abs(a.dc[0]) > 0.01 or abs(a.dc[1]) > 0.01:
        advice.append(tr("The signal sits off centre (DC offset). It's harmless when it's small, but it's often a sign of a "
                      "cheap sound card."))
    if a.zeros > 0.02 and not no_voice:
        advice.append(tr("There were tiny gaps in the sound. Another app may be fighting for the microphone, or the USB port is busy."))
        mark(WARN)

    head = {GOOD: "Your microphone sounds good", WARN: "Your microphone works; a few things could be better",
            BAD: "Your microphone needs attention"}[worst]
    if no_voice:
        head = tr("No voice was heard")
    if not advice:
        advice.append(tr("Nothing to change. Your voice will sound clear in clips and calls."))
    return head, worst, tiles, advice


# ---------------------------------------------------------------- the page

class MicPage(QWidget):
    _ready = Signal(object)         # work done on a worker thread, finished here

    def __init__(self, settings, library, notify):
        super().__init__()
        self._ready.connect(lambda fn: fn(), Qt.ConnectionType.QueuedConnection)
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.s, self.library, self.notify = settings, library, notify
        self.cap: audio.Capture | None = None
        self.cap_error = ""
        self.devices: list[audio.Device] = []
        self.state = "idle"             # idle | quiet | talk | result
        self.raw = bytearray()
        self.take: audio.Take | None = None
        self.take_fmt = None
        self.analysis = None
        self.report = ""
        self.rec = None                 # WavWriter while recording
        self.rec_started = 0.0
        self.rec_path = ""
        self._t0 = 0.0
        self.mon: audio.Monitor | None = None   # hearing yourself: the output, the capture it plays, the filters
        self.mon_cap: audio.Capture | None = None
        self.mon_fx: audio.Fx | None = None
        self.mon_slow = False                   # written from here (a sound helper without egc_listen), not natively
        self.mon_retry = 0.0                    # the output went (another default, unplugged): opened again after this
        self.mon_wait = 0                       # what the output was told to wait (0: not yet)
        self.mon_gaps = 0
        self._checked = 0.0
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, BAND, 0, 0)          # nothing scrolls under the window's buttons
        scroll = QScrollArea()
        scroll.setObjectName("pageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        body = QWidget()
        body.setObjectName("pageBody")
        scroll.setWidget(body)
        root = QVBoxLayout(body)
        root.setContentsMargins(28, 40 - BAND, 28, 24)
        root.setSpacing(16)
        self._width = PageWidth(scroll, root, PAGE_MOST, (28, 28))      # as wide as the Capture page at most
        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(theme.label(tr("Microphone"), "Title"))
        titles.addWidget(theme.label(tr("Hear how you sound, measured without loss, and record your voice exactly as the "
                                     "microphone sends it."), "Body", "dim"))
        head.addLayout(titles, 1)
        self.badge = Badge("", "dim")
        self.badge.hide()
        head.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        cols = QHBoxLayout()
        cols.setSpacing(16)
        root.addLayout(cols, 1)
        left = QVBoxLayout()
        left.setSpacing(16)
        right = QVBoxLayout()
        right.setSpacing(16)
        cols.addLayout(left, 1)
        cols.addLayout(right)

        # ---- the microphone and how it is opened
        dc, dl = card()
        top = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(theme.icon("mic", "accent").pixmap(20, 20))
        top.addWidget(ic)
        top.addWidget(theme.label(tr("Which microphone"), "Subtitle"))
        top.addStretch(1)
        self.refresh_btn = theme.icon_button("refresh", tr("Look for microphones again"), 14)
        self.refresh_btn.clicked.connect(self._fill_devices)
        top.addWidget(self.refresh_btn)
        dl.addLayout(top)
        self.device = Combo()
        self.device.currentIndexChanged.connect(self._device_changed)
        dl.addWidget(self.device)
        self.format = theme.label("", "Caption", "dim")
        dl.addWidget(self.format)
        mrow = QHBoxLayout()
        mrow.addWidget(theme.label(tr("Listen"), "Body", "dim"))
        self.mode = Segmented([m[0] for m in MODES], current=int(settings["mictest_mode"]))
        self.mode.setFixedWidth(330)
        self.mode.changed.connect(self._mode_changed)
        mrow.addWidget(self.mode)
        mrow.addStretch(1)
        dl.addLayout(mrow)
        self.mode_text = theme.label("", "Caption", "dim")
        self.mode_text.setWordWrap(True)
        dl.addWidget(self.mode_text)
        self.error = theme.label("", "Body")
        self.error.setProperty("role", "bad")
        self.error.setWordWrap(True)
        self.error.hide()
        dl.addWidget(self.error)
        left.addWidget(dc)

        # ---- the test
        tc, tl = card()
        top = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(theme.icon("test", "accent").pixmap(20, 20))
        top.addWidget(ic)
        top.addWidget(theme.label(tr("Microphone test"), "Subtitle"))
        top.addStretch(1)
        tl.addLayout(top)
        self.test_text = theme.label("", "Body", "dim")
        self.test_text.setWordWrap(True)
        tl.addWidget(self.test_text)
        self.step = theme.label("", "Title")
        self.step.hide()
        tl.addWidget(self.step)
        self.step_bar = QProgressBar()
        self.step_bar.setRange(0, 1000)
        self.step_bar.setTextVisible(False)
        self.step_bar.setFixedHeight(6)
        self.step_bar.hide()
        tl.addWidget(self.step_bar)
        # results
        self.result = QWidget()
        rl = QVBoxLayout(self.result)
        rl.setContentsMargins(0, 4, 0, 0)
        rl.setSpacing(12)
        vrow = QHBoxLayout()
        self.verdict_icon = QLabel()
        self.verdict_icon.setFixedSize(24, 24)
        self.verdict = theme.label("", "Subtitle")
        self.verdict.setWordWrap(True)
        vrow.addWidget(self.verdict_icon)
        vrow.addWidget(self.verdict, 1)
        rl.addLayout(vrow)
        self.advice = theme.label("", "Body")
        self.advice.setWordWrap(True)
        rl.addWidget(self.advice)
        self.tiles_grid = QGridLayout()
        self.tiles_grid.setSpacing(8)
        for c in range(4):
            self.tiles_grid.setColumnStretch(c, 1)          # four equal columns, whatever the words in them
        rl.addLayout(self.tiles_grid)
        self.tiles: list[Tile] = []
        self.takeview = TakeView()
        self.takeview.seek.connect(self._play_from)
        rl.addWidget(self.takeview)
        rl.addWidget(theme.label(tr("Sound by pitch: your voice (orange) and the quiet part (grey)"), "Caption", "dim"))
        self.take_spectrum = Spectrum(150)
        rl.addWidget(self.take_spectrum)
        self.result.hide()
        tl.addWidget(self.result)
        brow = QHBoxLayout()
        brow.setSpacing(8)
        self.play_btn = button(tr("Play"), None, "play")
        self.play_btn.clicked.connect(self._toggle_play)
        self.save_btn = button(tr("Save as WAV"), None, "save")
        self.save_btn.clicked.connect(self._save_take)
        self.copy_btn = button(tr("Copy report"), "ghost", "copy")
        self.copy_btn.clicked.connect(self._copy_report)
        self.start_btn = accent_button(tr("Start the test"))
        self.start_btn.clicked.connect(self.start_test)
        self.cancel_btn = button(tr("Stop"))
        self.cancel_btn.clicked.connect(self.cancel_test)
        for b in (self.play_btn, self.save_btn, self.copy_btn):
            brow.addWidget(b)
            b.hide()
        brow.addStretch(1)
        brow.addWidget(self.cancel_btn)
        self.cancel_btn.hide()
        brow.addWidget(self.start_btn)
        tl.addLayout(brow)
        left.addWidget(tc)
        left.addStretch(1)

        # ---- live
        lc, ll = card()
        lc.setFixedWidth(380)
        top = QHBoxLayout()
        top.addWidget(theme.label(tr("Live"), "Subtitle"))
        top.addStretch(1)
        self.live_state = theme.label("", "Caption", "dim")
        top.addWidget(self.live_state)
        ll.addLayout(top)
        self.meter = LevelMeter(channels=2, show_scale=True)
        ll.addWidget(self.meter)
        nums = QHBoxLayout()
        self.n_peak = self._num(tr("Peak"))
        self.n_rms = self._num(tr("Average"))
        self.n_lufs = self._num(tr("Loudness"))
        for w in (self.n_peak, self.n_rms, self.n_lufs):
            nums.addWidget(w[0])
        ll.addLayout(nums)
        self.live_spec = Spectrum(130)
        ll.addWidget(self.live_spec)
        right.addWidget(lc)

        # ---- hearing yourself, without the test
        hc, hl = card()
        hc.setFixedWidth(380)
        top = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(theme.icon("headphones", "accent").pixmap(20, 20))
        top.addWidget(ic)
        top.addWidget(theme.label(tr("Hear yourself"), "Subtitle"))
        top.addStretch(1)
        self.hear = ToggleSwitch(name=tr("Hear yourself"))
        self.hear.toggled.connect(lambda on: self._hear_sync())
        top.addWidget(self.hear)
        hl.addLayout(top)
        about = theme.label(tr("Your microphone in your ears as you talk, while this page is open. Use headphones: "
                               "from speakers the microphone hears itself and howls."), "Caption", "dim")
        about.setWordWrap(True)
        hl.addWidget(about)
        vrow = QHBoxLayout()
        vrow.addWidget(theme.label(tr("Volume"), "Body", "dim"))
        vrow.addStretch(1)
        self.hear_vol = VolumeControl(tr("Hear yourself"))
        self.hear_vol.set_value(self._int("mic_hear_volume", 100))
        self.hear_vol.changed.connect(self._hear_volume)
        vrow.addWidget(self.hear_vol)
        hl.addLayout(vrow)
        self.hear_how = Combo()
        self.hear_how.setAccessibleName(tr("What you hear"))
        self.hear_how.addItem(tr("As the microphone sends it"), False)
        self.hear_how.addItem(tr("With your filters"), True)
        self.hear_how.setCurrentIndex(1 if settings["mic_hear_filters"] else 0)
        self.hear_how.currentIndexChanged.connect(self._hear_how_changed)
        hrow = QHBoxLayout()
        hrow.addWidget(theme.label(tr("What you hear"), "Body", "dim"))
        hrow.addWidget(self.hear_how, 1)
        hl.addLayout(hrow)
        self.hear_note = theme.label("", "Caption", "dim")
        self.hear_note.setWordWrap(True)
        self.hear_note.hide()
        hl.addWidget(self.hear_note)
        right.addWidget(hc)
        settings.changed.connect(self._setting_changed)

        # ---- recording the voice
        rc, rcl = card()
        rc.setFixedWidth(380)
        top = QHBoxLayout()
        top.addWidget(theme.label(tr("Record your voice"), "Subtitle"))
        top.addStretch(1)
        rcl.addLayout(top)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.rec_btn = RoundAction("record")
        self.rec_btn.set_kind("record")
        self.rec_btn.clicked.connect(self.toggle_record)
        row.addWidget(self.rec_btn)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.rec_time = QLabel("0:00")
        self.rec_time.setFont(look.tabular("Title"))
        self.rec_info = theme.label(tr("Lossless, in the microphone's own format."), "Caption", "dim")
        self.rec_info.setWordWrap(True)
        col.addWidget(self.rec_time)
        col.addWidget(self.rec_info)
        row.addLayout(col, 1)
        rcl.addLayout(row)
        frow = QHBoxLayout()
        frow.addWidget(theme.label(tr("Save as"), "Body", "dim"))
        self.rec_format = Combo()
        self.rec_format.addItem(tr("WAV (lossless, plays anywhere)"), "wav")
        self.rec_format.addItem(tr("FLAC (lossless, about half the size)"), "flac")
        self.rec_format.setCurrentIndex(1 if settings["micrec_format"] == "flac" else 0)
        self.rec_format.currentIndexChanged.connect(lambda i: settings.set("micrec_format", self.rec_format.itemData(i)))
        frow.addWidget(self.rec_format, 1)
        rcl.addLayout(frow)
        right.addWidget(rc)
        right.addStretch(1)

        self._tick = QTimer(self, interval=33, timeout=self._update)
        self._fill_devices()
        self._mode_text()
        self._idle_text()

    def _int(self, key: str, default: int) -> int:
        try:
            return max(0, int(self.s[key]))
        except (TypeError, ValueError):
            return default

    def _num(self, name: str):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        v = QLabel("–")
        v.setFont(look.tabular("Strong"))
        lay.addWidget(v)
        lay.addWidget(theme.label(name, "Caption", "dim"))
        return w, v

    # ---------------------------------------------------------------- devices
    def _fill_devices(self):
        self.devices = audio.devices(False)
        want = self.s["mictest_device"]
        self.device.blockSignals(True)
        self.device.clear()
        for d in self.devices:
            self.device.addItem(theme.icon("mic"), d.name + (tr("  (Windows' default)") if d.default else ""), d.id)
        idx = next((i for i, d in enumerate(self.devices) if d.id == want), 0)
        if self.devices:
            self.device.setCurrentIndex(idx)
        self.device.blockSignals(False)
        if not self.devices:
            self.device.addItem(tr("No microphone was found"))
            self.device.setEnabled(False)
            self._set_error(tr("No microphone was found. Plug one in, then press the refresh button."))
        else:
            self.device.setEnabled(True)
        self._describe()
        if self.isVisible():
            self._open()

    def _current(self) -> audio.Device | None:
        i = self.device.currentIndex()
        return self.devices[i] if 0 <= i < len(self.devices) else None

    def _describe(self):
        d = self._current()
        if d is None:
            self.format.setText("")
            return
        own = d.format_text
        self.format.setText(tr("Its own format: {own}  ·  Windows shares it as {value:g} kHz, {ch}", own=own, value=d.mix_rate / 1000, ch=audio.channels_text(d.mix_channels)))
        raw_ok = d.raw_supported
        self.mode.setToolTip("" if raw_ok else tr("This microphone has no raw stream; Raw will be the same as Shared."))

    def _device_changed(self, i: int):
        d = self._current()
        if d:
            self.s.set("mictest_device", d.id)
        self._describe()
        if self.state in ("quiet", "talk"):
            self.cancel_test()
        if self.rec:
            self.stop_record()
        self._reopen()

    def _mode_changed(self, i: int):
        self.s.set("mictest_mode", i)
        self._mode_text()
        if self.state in ("quiet", "talk"):
            self.cancel_test()
        if self.rec:
            self.stop_record()
        self._reopen()

    def _mode_text(self):
        self.mode_text.setText(MODES[self.mode.current][1])

    def _set_error(self, text: str):
        self.error.setText(text)
        self.error.setVisible(bool(text))

    # ---------------------------------------------------------------- the capture, only while needed
    def _open(self):
        if self.cap is not None:
            return
        d = self._current()
        if d is None:
            return
        mode = [audio.SHARED, audio.RAW, audio.EXCLUSIVE][self.mode.current]
        try:
            self.cap = audio.Capture(d.id, loopback=False, mode=mode)
            self._set_error("")
            got = self.cap.format_text
            how = {audio.SHARED: "shared", audio.RAW: "raw", audio.EXCLUSIVE: "exclusive"}.get(self.cap.mode, "")
            if mode == audio.RAW and not self.cap.raw_accepted:
                how = tr("shared (no raw stream)")
            self.live_state.setText(f"{got} · {how}")
            self.badge.setText(tr("Listening"))
            self.badge.set_role("good")
            self.badge.show()
            self._hear_sync()
        except audio.CaptureError as e:
            self.cap = None
            msg = str(e)
            if mode == audio.EXCLUSIVE and "Another program" in msg:
                msg += tr(". Instant replay, a call or another app may be using it; Shared and Raw still work.")
            self._set_error(msg)
            self.live_state.setText("")
            self.badge.setText(tr("Can't listen"))
            self.badge.set_role("bad")
            self.badge.show()
        self.meter.clear()
        self._tick.start()

    def _close(self):
        self._tick.stop()
        self._hear_stop()
        if self.cap is not None:
            self.cap.close()
            self.cap = None
        self.meter.clear()
        self.badge.hide()

    def _reopen(self):
        busy = self.state in ("quiet", "talk") or self.rec is not None
        if busy:
            return
        self._close()
        if self.isVisible():
            self._open()

    def showEvent(self, e):
        super().showEvent(e)
        self._open()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._hear_stop()                      # heard only while it's on screen (the switch stays as it was)
        if self.state not in ("quiet", "talk") and self.rec is None:
            self._close()                      # nothing on screen, nothing running: no work at all

    # ---------------------------------------------------------------- every frame
    def _update(self):
        cap = self.cap
        if cap is None:
            return
        data, _ = cap.read()
        if data and self.mon_slow and self.mon is not None:
            self.mon.write(self.mon_fx.run(data, cap.channels, cap.bits, cap.is_float) if self.mon_fx else data, cap)
        if self.hear.isChecked() and time.monotonic() - self._checked > 0.5:
            self._hear_sync()                  # recording started or stopped, the output went: twice a second
        if data:
            if self.state in ("quiet", "talk"):
                self.raw += data
            if self.rec is not None:
                self.rec.write(data)
        m = cap.meter()
        if self.isVisible():
            ch = cap.channels
            peak = m.peak if ch > 1 else (m.peak[0], m.peak[0])
            rms = m.rms if ch > 1 else (m.rms[0], m.rms[0])
            self.meter.channels = 2 if ch > 1 else 1
            self.meter.set_levels(peak, rms, m.clips[0] + m.clips[1] > 0)
            self.n_peak[1].setText(tr("{db} dB", db=db(max(peak))))
            self.n_rms[1].setText(tr("{db} dB", db=db(max(rms))))
            self.n_lufs[1].setText(tr("{db} LUFS", db=db(m.momentary)) if m.momentary > -150 else "–")
            spec = cap.spectrum(160, 20.0, 20000.0, 4096)
            if spec:
                self.live_spec.set_curves([(spec, "accent")], min(20000.0, cap.rate / 2))
        # the test's steps
        if self.state in ("quiet", "talk"):
            t = time.monotonic() - self._t0
            if self.state == "quiet":
                self.step_bar.setValue(int(min(1.0, t / QUIET) * 1000))
                left = max(0, math.ceil(QUIET - t))
                self.test_text.setText(tr("Measuring the room… {left}", left=left))
                if t >= QUIET:
                    self.state = "talk"
                    self.step.setText(tr("Now talk as you normally do"))
                    self.test_text.setText(tr("For example, count from one to twenty, or say what you'd say in a game."))
            else:
                tt = t - QUIET
                self.step_bar.setValue(int(min(1.0, tt / TALK) * 1000))
                if tt >= TALK:
                    self._finish_test()
        if self.rec is not None:
            s = int(time.monotonic() - self.rec_started)
            self.rec_time.setText(f"{s // 60}:{s % 60:02d}")
        if self.take is not None and self.state == "result":
            pos = audio.play_position()
            if pos >= 0:
                self.takeview.pos = pos
                self.takeview.update()
            elif self.takeview.pos is not None:
                self.takeview.pos = None
                self.takeview.update()
                self.play_btn.setText(tr("Play"))
                self.play_btn.setIcon(theme.icon("play"))
        if not self.isVisible() and self.state not in ("quiet", "talk") and self.rec is None:
            self._close()

    # ---------------------------------------------------------------- hearing yourself
    def _hear_how_changed(self, i: int):
        self.s.set("mic_hear_filters", bool(self.hear_how.itemData(i)))
        self._hear_sync()

    def _hear_volume(self, v: int):
        self.s.set("mic_hear_volume", int(v))
        if self.mon is not None:
            self.mon.volume(min(v, 400) / 100.0)

    def _setting_changed(self, key: str):
        if key in ("sound_filters", "mic", "mic_monitor", "system_audio", "mic_hear_filters") and self.hear.isChecked():
            self._hear_sync()

    def _hearing_twice(self) -> tuple[bool, bool]:
        """While Hindsight records: (Settings › Sound › Hear my microphone already plays the microphone back, PC sound
        is recorded from where this plays, so it would have the voice in it too)."""
        hub = self._hub()
        if hub is None or not getattr(hub, "capturing", False):
            return False, False
        if self.s["mic"] and self.s["mic_monitor"]:
            return True, False
        left_out = getattr(hub, "_heard_in_pc_sound", None)    # PC sound recorded without Hindsight's own sound
        try:
            mine_left_out = bool(left_out()) if callable(left_out) else False
        except Exception:
            mine_left_out = False
        return False, bool(self.s["system_audio"]) and not mine_left_out

    def _hear_sync(self):
        """Hearing yourself as things are now: started, followed (another microphone, mode, rate, filters, output) or
        stopped, with a note when it can't or shouldn't."""
        self._checked = time.monotonic()
        cap = self.cap
        note, role = "", "dim"
        twice, in_pc = self._hearing_twice()
        want = self.hear.isChecked() and self.isVisible() and cap is not None
        if want and twice:
            want = False
            note, role = tr("Hindsight already plays your microphone back while it records (Settings › Sound › Hear "
                            "my microphone), so it isn't played twice here."), "warn"
        if not want:
            self._hear_stop()
        else:
            m = self.mon
            if m is not None and (self.mon_cap is not cap or m.rate != cap.rate or m.ended()):
                if m.ended():
                    self.mon_retry = time.monotonic() + 2.0
                self._hear_stop()
                m = None
            if m is None and time.monotonic() >= self.mon_retry:
                try:
                    m = audio.Monitor(cap.rate)
                except (audio.CaptureError, OSError):
                    m = None
                    self.mon_retry = time.monotonic() + 5.0
                if m is not None:
                    m.volume(min(self.hear_vol.value, 400) / 100.0)
                    self.mon, self.mon_cap = m, cap
                    self.mon_wait, self.mon_gaps = 0, 0
            if m is None:
                note, role = tr("Your speakers or headphones can't be opened just now. Trying again…"), "warn"
            else:
                self._hear_filters(cap)
                # as little waiting as plays without gaps: the least to begin with, a little more after each gap (a
                # microphone sending unevenly; written from here, every frame of the page)
                gaps = m.stats()["gaps"]
                least = HEAR_WAIT if not self.mon_slow else 45
                want = min(HEAR_WAIT_MOST, max(least, self.mon_wait + (HEAR_STEP if gaps > self.mon_gaps else 0)))
                if want != self.mon_wait:
                    m.wait(want)
                self.mon_wait, self.mon_gaps = want, gaps
                if in_pc:
                    note, role = tr("Hindsight is recording PC sound, which hears this too: while it's on, your voice "
                                    "is in clips twice."), "warn"
                elif self.hear_how.currentData() and not filters.count_on(self.s, "mic"):
                    note = tr("Your microphone has no filters on. Add them beside it on the main screen.")
                elif self.hear_how.currentData() and filters.late_ms(filters.chain(self.s, "mic")) >= 1:
                    note = tr("Noise suppression gives the sound out about {ms} ms late; it's put back where it belongs, "
                              "so it stays in time with the picture.",
                              ms=round(filters.late_ms(filters.chain(self.s, "mic"))))
        self._heard_here(self.mon is not None)
        if self.hear_note.text() != note:
            self.hear_note.setText(note)
        if self.hear_note.property("role") != role:
            self.hear_note.setProperty("role", role)
            self.hear_note.style().unpolish(self.hear_note)
            self.hear_note.style().polish(self.hear_note)
        self.hear_note.setVisible(bool(note))

    def _hear_filters(self, cap: audio.Capture):
        """The microphone's filters on what's heard (a chain of its own, changed as they're changed), or none."""
        spec = filters.spec(filters.chain(self.s, "mic")) if self.hear_how.currentData() else ""
        fx = self.mon_fx
        if fx is not None and (not spec or fx.rate != cap.rate):
            self.mon_fx = None
            if self.mon_cap is not None:
                self.mon_cap.listen(self.mon, None)            # no longer used by the capture's thread before it goes
            fx.close()
            fx = None
        if spec and fx is None:
            try:
                fx = self.mon_fx = audio.Fx(cap.rate)
            except OSError:
                fx = None
        if fx is not None:
            fx.set(spec)
        self.mon_slow = not cap.listen(self.mon, fx)

    def _hear_stop(self):
        m, cap, fx = self.mon, self.mon_cap, self.mon_fx
        self.mon = self.mon_cap = self.mon_fx = None
        self.mon_slow = False
        if cap is not None:
            cap.listen(None)                    # the capture's thread lets go of them first
        if m is not None:
            m.close()
        if fx is not None:
            fx.close()
        self._heard_here(False)

    def _hub(self):
        """The engine's sound (what it records now), or None."""
        return getattr(getattr(self.window(), "engine", None), "hub", None)

    def _heard_here(self, on: bool):
        """PC sound leaves Hindsight's own sound out while this plays (and records it again after), at once."""
        if audio.heard_here() == on:
            return
        audio.set_heard_here(on)
        eng = getattr(self.window(), "engine", None)
        hub = self._hub()
        if hub is not None and getattr(hub, "capturing", False) and hasattr(eng, "sound_changed"):
            try:
                eng.sound_changed()
            except Exception:
                pass

    # ---------------------------------------------------------------- the test
    def _idle_text(self):
        self.test_text.setText(tr("About {number} seconds: first stay quiet so the room can be measured, then talk as you normally do. Nothing leaves your PC.", number=int(QUIET + TALK)))

    def start_test(self):
        audio.stop_playing()
        if self.cap is None:
            self._open()
        if self.cap is None:
            return
        self.cap.read()
        self.raw = bytearray()
        self.take = None
        self.result.hide()
        for b in (self.play_btn, self.save_btn, self.copy_btn):
            b.hide()
        self.start_btn.hide()
        self.cancel_btn.show()
        self.state = "quiet"
        self._t0 = time.monotonic()
        self.step.setText(tr("Stay quiet"))
        self.step.show()
        self.step_bar.setValue(0)
        self.step_bar.show()
        self.device.setEnabled(False)
        self.mode.setEnabled(False)

    def cancel_test(self):
        self.state = "idle"
        self.raw = bytearray()
        self._end_steps()
        self._idle_text()
        self.start_btn.setText(tr("Start the test"))

    def _end_steps(self):
        self.step.hide()
        self.step_bar.hide()
        self.cancel_btn.hide()
        self.start_btn.show()
        self.device.setEnabled(bool(self.devices))
        self.mode.setEnabled(True)

    def _finish_test(self):
        cap = self.cap
        data, _ = cap.read()
        self.raw += data
        self.state = "result"
        self._end_steps()
        self.start_btn.setText(tr("Test again"))
        fmt = (cap.rate, cap.channels, cap.bits, cap.is_float, cap.valid_bits)
        own = (self._current().valid_bits or self._current().bits) if self._current() else 0
        self._analyse(bytes(self.raw), fmt, own)

    def test_file(self, path: str):
        """For checking the page with a known take (tools/shot.py "mictake <wav>"): 3 s quiet, then talking."""
        raw, rate, ch, bits, valid, flt = audio.read_wav(path)
        self.raw = bytearray(raw)
        self.state = "result"
        self.start_btn.setText(tr("Test again"))
        self._analyse(raw, (rate, ch, bits, flt, valid), valid)

    def _analyse(self, raw: bytes, fmt, own_bits: int):
        self.take_fmt = fmt
        self.own_bits = own_bits
        self.test_text.setText(tr("Working it out…"))

        def work():
            take = audio.Take(raw, fmt[0], fmt[1], fmt[2], fmt[3], fmt[4])
            secs = take.seconds
            quiet = (0.5, min(QUIET - 0.2, secs))
            talk = (QUIET + 0.3, secs)
            a = take.analyze(quiet, talk)
            lo, hi = take.envelope(400)
            sp_talk = take.spectrum(talk[0], talk[1], 160, 20, 20000)
            sp_quiet = take.spectrum(quiet[0], quiet[1], 160, 20, 20000)
            self._ready.emit(lambda: self._show_result(take, a, lo, hi, sp_talk, sp_quiet, quiet, talk))
        threading.Thread(target=work, daemon=True).start()

    def _show_result(self, take, a, lo, hi, sp_talk, sp_quiet, quiet, talk):
        self.take, self.analysis = take, a
        fmt = self.take_fmt
        if a.talk_share >= 0.08 and a.talk_level > -70 and a.noise > -150:
            # the noise gate's level for recordings: above the room, well under the voice
            gate = max(a.noise + 8, min(a.talk_level - 18, (a.noise + a.talk_level) / 2))
            self.s.set("mic_gate_db", round(gate, 1))
            self.s.set("mic_gate_tested", True)
        head, role, tiles, advice = judge(a, fmt[1], fmt[3], self.own_bits)
        glyph = {GOOD: "check", WARN: "warning", BAD: "error"}.get(role, "info")
        self.verdict_icon.setPixmap(theme.icon(glyph, role if role in (GOOD, WARN, BAD) else "info").pixmap(22, 22))
        self.verdict.setText(head)
        self.advice.setText("\n".join(f"•  {x}" for x in advice))
        for t in self.tiles:
            t.setParent(None)
        self.tiles = []
        for i, (name, value, r, note) in enumerate(tiles):
            t = Tile(name)
            t.set(value, r, note)
            self.tiles_grid.addWidget(t, i // 4, i % 4)
            self.tiles.append(t)
        self.takeview.set_take(lo, hi, take.seconds, quiet, talk)
        self.take_spectrum.set_curves([(sp_talk, "accent"), (sp_quiet, "dim")], min(20000.0, fmt[0] / 2))
        self.take_spectrum.marker = edge(a) if 0 < edge(a) < 15000 else None
        self.result.show()
        for b in (self.play_btn, self.save_btn, self.copy_btn):
            b.show()
        mode_name = MODES[self.mode.current][0].lower()
        d = self._current()
        self.test_text.setText(f"{d.name if d else 'Microphone'} · {fmt_text(fmt)} · {mode_name}")
        self.report = self._make_report(head, tiles, advice)

    def _make_report(self, head, tiles, advice) -> str:
        d = self._current()
        a = self.analysis
        lines = [tr("Hindsight microphone test — {strftime}", strftime=time.strftime('%d %B %Y %H:%M')),
                 tr("Microphone: {value}", value=d.name if d else '?'), tr("Format: {fmt_text}, {lower}", fmt_text=fmt_text(self.take_fmt), lower=MODES[self.mode.current][0].lower()), "", head, ""]
        lines += [f"{n}: {v} — {note}" for n, v, _, note in tiles]
        lines += ["", tr("Loudness: {db} LUFS · peak {db2} dBFS · true peak {db3} dBTP · crest {crest:.1f} dB", db=db(a.lufs), db2=db(a.peak), db3=db(a.true_peak), crest=a.crest), ""]
        lines += [f"- {x}" for x in advice]
        return "\n".join(lines)

    def _toggle_play(self):
        if audio.play_position() >= 0:
            audio.stop_playing()
            self.play_btn.setText(tr("Play"))
            self.play_btn.setIcon(theme.icon("play"))
        else:
            self._play_from(0.0)

    def _play_from(self, t: float):
        if self.take is not None and self.take.play(t):
            self.play_btn.setText(tr("Stop"))
            self.play_btn.setIcon(theme.icon("stop"))
            if not self._tick.isActive():
                self._tick.start()

    def _folder(self):
        f = self.s.output_folder() / "Microphone"
        f.mkdir(parents=True, exist_ok=True)
        return f

    def _save_take(self):
        if self.take is None:
            return
        rate, ch, bits, flt, valid = self.take_fmt
        path = self._folder() / f"Mic test {time.strftime('%Y-%m-%d %H-%M-%S')}.wav"
        w = audio.WavWriter(str(path), rate, ch, bits, valid, flt)
        w.write(bytes(self.raw))
        w.close()
        self.library.scan()
        self.notify(tr("Saved: {name}", name=path.name), "good", tr("Show"), lambda: subprocess.Popen(["explorer", "/select,", str(path)]))

    def _copy_report(self):
        QApplication.clipboard().setText(self.report)
        self.notify(tr("The report is copied."), "good")

    # ---------------------------------------------------------------- recording
    def toggle_record(self):
        if self.rec is None:
            self.start_record()
        else:
            self.stop_record()

    def start_record(self):
        if self.state in ("quiet", "talk"):
            return
        if self.cap is None:
            self._open()
        if self.cap is None:
            return
        cap = self.cap
        self.cap.read()
        self.rec_path = str(self._folder() / f"Voice {time.strftime('%Y-%m-%d %H-%M-%S')}.wav")
        try:
            self.rec = audio.WavWriter(self.rec_path, cap.rate, cap.channels, cap.bits, cap.valid_bits, cap.is_float)
        except OSError as e:
            self.notify(tr("The recording can't be started: {e}", e=e), "bad")
            return
        self.rec_started = time.monotonic()
        self.rec_btn.set_kind("stop")
        self.rec_btn.setToolTip(tr("Stop recording"))
        self.rec_info.setText(tr("Recording · {format_text} · {lower}", format_text=cap.format_text, lower=MODES[self.mode.current][0].lower()))
        self.device.setEnabled(False)
        self.mode.setEnabled(False)
        self.start_btn.setEnabled(False)

    def stop_record(self):
        if self.rec is None:
            return
        if self.cap is not None:
            data, _ = self.cap.read()
            self.rec.write(data)
        self.rec.close()
        self.rec = None
        self.rec_btn.set_kind("record")
        self.rec_btn.setToolTip(tr("Start recording"))
        self.device.setEnabled(bool(self.devices))
        self.mode.setEnabled(True)
        self.start_btn.setEnabled(True)
        path = self.rec_path
        secs = time.monotonic() - self.rec_started
        self.rec_time.setText("0:00")
        self.rec_info.setText(tr("Lossless, in the microphone's own format."))
        if secs < 0.5:
            try:
                os.remove(path)
            except OSError:
                pass
            return
        if self.rec_format.currentData() != "flac" or getattr(self, "_quitting", False):
            self._saved(path)
            return
        d = self._current()
        own = (d.valid_bits or d.bits) if d else 0
        self.rec_info.setText(tr("Making the FLAC and checking it against the recording…"))

        def work():
            try:
                flac = audio.wav_to_flac(path, own)
            except (OSError, ValueError):
                flac = None
            self._ready.emit(lambda: self._saved(flac or path, flac is None))
        threading.Thread(target=work, daemon=True).start()

    def _saved(self, path: str, kept_wav: bool = False):
        """A voice recording is done: say where it is (and why it stayed a WAV when FLAC was asked for)."""
        if self.rec is None:
            self.rec_info.setText(tr("Lossless, in the microphone's own format."))
        self.library.scan()
        text = tr("Voice saved: {basename}", basename=os.path.basename(path))
        if kept_wav:
            text += tr(". FLAC couldn't hold this recording bit for bit, so it stayed a WAV.")
        self.notify(text, "good", tr("Show"), lambda: subprocess.Popen(["explorer", "/select,", os.path.normpath(path)]))

    def shutdown(self):
        self._quitting = True                   # a recording still running is kept as WAV: no waiting at quit
        if self.rec is not None:
            self.stop_record()
        audio.stop_playing()
        self._close()

