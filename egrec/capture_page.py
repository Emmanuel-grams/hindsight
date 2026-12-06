"""The start page: instant replay, recording, what's captured, and the sound going in."""
from __future__ import annotations

import math
import os

from PySide6.QtCore import QEvent, QFileInfo, QRegularExpression, QSize, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QPainter, QRegularExpressionValidator
from PySide6.QtWidgets import (QBoxLayout, QDialog, QFileDialog, QFileIconProvider, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QScrollArea, QSlider, QTimeEdit,
                               QToolButton, QVBoxLayout, QWidget)

from . import eg_theme as theme
from .chrome import BAND
from . import audio, filters, filters_dialog, hotkeys, i18n, look, replay_guard, sources
from .preview import PreviewView
from .widgets import (Badge, Combo, DurationSpin, LevelMeter, RoundAction, Segmented, ToggleSwitch, ToolStrip,
                      accent_button, button, card)
from .i18n import tr, trn

REPLAY_LENGTHS = [(15, tr("15 seconds")), (30, tr("30 seconds")), (60, tr("1 minute")), (120, tr("2 minutes")), (300, tr("5 minutes")),
                  (600, tr("10 minutes")), (1200, tr("20 minutes"))]
FPS = [30, 60, 120, 144, 240]
LAYOUTS = [("side", tr("Side by side")), ("stack", tr("One above the other")), ("pip", tr("Picture in picture")),
           ("follow", tr("The screen you're using"))]


def fps_items(engine) -> list:
    """The frame rates, and the screen's own (Native, with the rate it is now)."""
    native = engine.native_fps() if engine is not None else 60
    return [(f, f"{f} fps") for f in FPS] + [(0, tr("Native: {native} fps", native=native))]
KINDS = {"window": 1, "screens": 2, "card": 3}          # the source's place in What's captured (screen, region: 0)
RESOLUTIONS = [("native", tr("Native")), ("2160", "2160p"), ("1440", "1440p"), ("1080", "1080p"), ("720", "720p"),
               ("custom", tr("Custom"))]
QUALITY = [("standard", tr("Standard")), ("high", tr("High")), ("very_high", tr("Very high")), ("near_lossless", tr("Near lossless")),
           ("lossless", tr("Lossless"))]


def keycap(text: str) -> QLabel:
    lab = QLabel()
    lab.setObjectName("keycap")
    lab.setFont(theme.font("Caption"))
    set_keycap(lab, text)
    return lab


def set_keycap(lab: QLabel, value: str):
    """The action's keys ("Alt+F10" or "F8 or Num 1"); hidden when it has none."""
    lab.setText(hotkeys.tip_text(value))
    show_if(lab, bool(hotkeys.split(value)))


def show_if(w: QWidget, on: bool):
    """Hide, or show again once it's in the page (shown without a parent it would open as a window of its own)."""
    if not on:
        w.hide()
    elif w.parentWidget() is not None:
        w.show()


class StartAtDialog(QDialog):
    """When a recording starts by itself, and how long it goes on."""

    def __init__(self, parent):
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowCloseButtonHint)
        self.setWindowTitle(tr("Start recording at a time"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.addWidget(theme.label(tr("Start at"), "Strong"), 0, 0)
        self.at = QTimeEdit(QTime.currentTime().addSecs(15 * 60))
        self.at.setDisplayFormat("HH:mm")
        self.at.setAccessibleName(tr("Start at"))
        self.at.setFixedWidth(120)
        grid.addWidget(self.at, 0, 1)
        grid.addWidget(theme.label(tr("Record for"), "Strong"), 1, 0)
        self.length_box = Combo()
        for secs, words in ((0, tr("Until I stop it")), (15 * 60, tr("15 minutes")), (30 * 60, tr("30 minutes")), (3600, tr("1 hour")),
                            (7200, tr("2 hours")), (3 * 3600, tr("3 hours"))):
            self.length_box.addItem(words, secs)
        self.length_box.setAccessibleName(tr("Record for"))
        self.length_box.setFixedWidth(200)
        grid.addWidget(self.length_box, 1, 1)
        lay.addLayout(grid)
        self.note = theme.label("", "Caption", "dim")
        lay.addWidget(self.note)
        self.at.timeChanged.connect(self._note)
        self._note()
        row = QHBoxLayout()
        row.addStretch(1)
        ok = accent_button(tr("Set the timer"))
        cancel = button(tr("Cancel"))
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        row.addWidget(ok)
        row.addWidget(cancel)
        lay.addSpacing(6)
        lay.addLayout(row)

    def when(self) -> float:
        """The next time it's that time (today, or tomorrow if it has gone)."""
        import datetime
        now = datetime.datetime.now()
        t = self.at.time()
        at = now.replace(hour=t.hour(), minute=t.minute(), second=0, microsecond=0)
        if at <= now:
            at += datetime.timedelta(days=1)
        return at.timestamp()

    def length(self) -> float:
        return float(self.length_box.currentData() or 0)

    def _note(self):
        import time as _t
        mins = max(0, int((self.when() - _t.time()) // 60))
        self.note.setText(tr("In {h} h {m} min. Hindsight has to be running then (the tray is enough).", h=mins // 60, m=mins % 60)
                          if mins >= 60 else trn("In {n} minute. Hindsight has to be running then (the tray is enough).",
                                 "In {n} minutes. Hindsight has to be running then (the tray is enough).", mins))

    def showEvent(self, e):
        super().showEvent(e)
        theme.set_caption_colour(self)


def clock(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 3600:d}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:d}:{s % 60:02d}"


def length_text(seconds: int) -> str:
    """ "1 minute", "2 minutes 30 seconds", "1 hour 5 minutes"."""
    known = next((t for s, t in REPLAY_LENGTHS if s == seconds), None)
    if known:
        return known
    h, m, s = seconds // 3600, seconds // 60 % 60, seconds % 60

    parts = [trn("{n} hour", "{n} hours", h) if h else "", trn("{n} minute", "{n} minutes", m) if m else "",
             trn("{n} second", "{n} seconds", s) if s else ""]
    return " ".join(x for x in parts if x) or trn("{n} second", "{n} seconds", 0)


SMALL_PREVIEW = (300, 156)      # the preview card's width and the picture's height, beside the page
# The page's width: the side column (the preview, Latest) is SIDE_MIN wide until the cards have all the room they ask
# for (the Recording card's tools with their words), then grows to SIDE_MAX (a bigger preview on a big screen); the
# cards stop at LEFT_MOST, the page centred past that (a switch 1400 px from its words is hard to pair). Too narrow for
# both side by side, the side column goes under the cards.
SIDE_MIN, SIDE_MAX, LEFT_MOST, PAGE_MARGIN = 300, 480, 1400, 28


class BufferBar(QWidget):
    """How much of the replay is ready: a thin bar that fills up to the chosen length."""

    def __init__(self):
        super().__init__()
        self.have, self.want = 0.0, 120.0
        self.on = False
        self.setFixedHeight(6)
        theme.notifier.changed.connect(self.update)

    def set_value(self, have: float, want: float, on: bool):
        self.have, self.want, self.on = have, want, on
        self.update()

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(k.field)
        p.drawRoundedRect(self.rect(), 3, 3)
        if self.on and self.want > 0:
            w = self.width() * min(1.0, self.have / self.want)
            p.setBrush(k.accent)
            p.drawRoundedRect(0, 0, int(w), self.height(), 3, 3)


SLOT = 24                       # a sound's filters shown (when it has some), beside its name


def _slot() -> QWidget:
    w = QWidget()
    w.setFixedWidth(SLOT)
    QHBoxLayout(w).setContentsMargins(0, 0, 0, 0)
    return w


class FilterButtons:
    """A sound's + (add a filter) and ⋯ (more: its filters, copy, paste…) buttons, and a filter sign beside its name
    while it has filters (a click opens them). The row's owner fills the menus (see CapturePage._filter_buttons)."""

    def __init__(self, title: str):
        self.add = theme.icon_button("add", tr("Add a filter to {title}", title=title), 14)
        self.add.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.add.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        self.more = theme.icon_button("more", tr("More for {title}", title=title), 14)
        self.sign = theme.icon_button("filter", "", 14)
        self.sign.setFixedSize(SLOT, SLOT)
        self.sign.setAutoRaise(True)
        self.slot = _slot()
        self.slot.layout().addWidget(self.sign, 0, Qt.AlignmentFlag.AlignCenter)
        self.sign.hide()
        self.title, self.count = title, 0
        theme.notifier.changed.connect(self._paint)

    def show_filters(self, chain: list[dict]):
        self.count = sum(1 for f in chain if f["on"])
        self.sign.setVisible(bool(chain))
        self.sign.setToolTip(tr("Filters on {title}: {summary}. Click to change them.", title=self.title, summary=filters.summary(chain)))
        self.sign.setAccessibleName(tr("Filters on {title}", title=self.title))
        self.more.setToolTip(tr("More for {title}", title=self.title) + (trn(" ({n} filter)", " ({n} filters)", len(chain))
                                                          if chain else ""))
        self._paint()

    def _paint(self):
        self.sign.setIcon(theme.icon("filter", "accent" if self.count else "dim"))


class MuteButton(QToolButton):
    """Mute: the sound's track stays in the capture, silent, so instant replay goes on as it is (an on/off switch
    changed which tracks there were, and capture had to start again). `off`: the sound isn't recorded at all (Settings
    › Sound); then a click asks for it to be recorded."""

    def __init__(self, glyph: str, muted_glyph: str, name: str, what: str = tr("its track stays, silent")):
        super().__init__()
        self.glyph, self.muted_glyph, self.name, self.what = glyph, muted_glyph, name, what
        self.off = False
        self.setCheckable(True)
        self.setAutoRaise(True)
        self.setFixedSize(30, 30)
        self.setIconSize(QSize(16, 16))
        self.setAccessibleName(tr("Mute {name}", name=name))
        self.toggled.connect(self.paint)
        theme.notifier.changed.connect(self.paint)
        self.paint()

    def paint(self, *_):
        quiet = self.isChecked() or self.off
        self.setIcon(theme.icon(self.muted_glyph if quiet else self.glyph, "bad" if quiet else "dim"))
        if self.off:
            self.setToolTip(tr("{name} isn't recorded. Click to record it (capture starts again).", name=self.name))
        elif self.isChecked():
            self.setToolTip(tr("Unmute {name}", name=self.name))
        else:
            self.setToolTip(tr("Mute {name}: {what}", name=self.name, what=self.what))

    def set_muted(self, muted: bool):
        self.blockSignals(True)
        self.setChecked(bool(muted))
        self.blockSignals(False)
        self.paint()


class PercentField(QLineEdit):
    """The volume's number, typed: Enter or leaving it keeps it, Esc puts it back, Up and Down change it by 1 (with Shift
    by 10). Reads as plain text until pointed at or clicked."""
    committed = Signal(int)

    def __init__(self, name: str):
        super().__init__("100%")
        self.value = 100
        self.setValidator(QRegularExpressionValidator(QRegularExpression(r"\s*\d{0,9}\s*%?\s*"), self))
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setFixedSize(46, 24)
        self.setAccessibleName(tr("{name}: volume in percent", name=name))
        self.setToolTip(tr("Type any volume. Above 200 % the slider stays at its end; loud sounds may clip."))
        self.editingFinished.connect(self._commit)
        theme.notifier.changed.connect(self._style)
        self._style()

    def _style(self):
        k = theme.tokens()
        self.setStyleSheet(
            "QLineEdit { background: transparent; border: 1px solid transparent; border-radius: 4px; padding: 0 3px;"
            f" min-height: 0; color: {k.text2.name()}; }}"
            f" QLineEdit:hover {{ border-color: {k.border.name()}; }}"
            f" QLineEdit:focus {{ background: {k.field.name()}; border-color: {k.accent.name()}; color: {k.text.name()}; }}"
            f" QLineEdit:disabled {{ color: {k.text3.name()}; }}")
        self.setFont(look.tabular("Caption"))

    def show_value(self, v: int):
        self.value = int(v)
        if not self.hasFocus():
            self.setText(f"{self.value}%")

    def _commit(self):
        digits = "".join(ch for ch in self.text() if ch.isdigit())
        if digits:
            v = int(digits)
            self.setText(f"{v}%")
            if v != self.value:
                self.value = v
                self.committed.emit(v)
        else:
            self.setText(f"{self.value}%")

    def focusInEvent(self, e):
        super().focusInEvent(e)
        QTimer.singleShot(0, self.selectAll)            # typing replaces it

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key.Key_Escape:
            self.setText(f"{self.value}%")
            self.clearFocus()
            return
        if k in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            step = 10 if e.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            self._commit()
            v = max(0, self.value + (step if k == Qt.Key.Key_Up else -step))
            self.setText(f"{v}%")
            self._commit()
            self.selectAll()
            return
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._commit()
            self.clearFocus()
            return
        super().keyPressEvent(e)


class VolumeControl(QWidget):
    """A sound's volume in recordings: a slider from 0 to 200 %, and the number, which can be typed with no top. Above
    200 % the slider stays at its end; moving it sets the volume from the slider again."""
    changed = Signal(int)
    SLIDER_TOP = 200

    def __init__(self, name: str, tip: str = ""):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, self.SLIDER_TOP)
        self.slider.setValue(100)
        self.slider.setFixedWidth(90)
        self.slider.setAccessibleName(tr("{name} volume", name=name))
        if tip:
            self.slider.setToolTip(tip)
        self.field = PercentField(name)
        lay.addWidget(self.slider)
        lay.addWidget(self.field)
        self.value = 100
        self.slider.valueChanged.connect(self._slid)
        self.field.committed.connect(self._typed)

    @property
    def dragging(self) -> bool:
        return self.slider.isSliderDown()

    def set_value(self, v: int):
        """Shown as it is (a change made elsewhere); nothing is sent."""
        self.value = max(0, int(v))
        self.slider.blockSignals(True)
        self.slider.setValue(min(self.value, self.SLIDER_TOP))
        self.slider.blockSignals(False)
        self.field.show_value(self.value)

    def _slid(self, v: int):
        self.value = v
        self.field.show_value(v)
        self.changed.emit(v)

    def _typed(self, v: int):
        self.value = v
        self.slider.blockSignals(True)
        self.slider.setValue(min(v, self.SLIDER_TOP))
        self.slider.blockSignals(False)
        self.changed.emit(v)


class SoundRow(QWidget):
    """One sound going in: icon, name, device, meter, volume, mute."""
    deviceChanged = Signal(str)
    volumeChanged = Signal(int)
    muteToggled = Signal(bool)
    recordWanted = Signal()             # clicked while it isn't recorded at all

    def __init__(self, glyph: str, title: str, output: bool):
        super().__init__()
        self.output = output
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.icon = QLabel()
        self.icon.setFixedSize(20, 20)
        self.glyph = glyph
        self.title = theme.label(i18n.name(title), "Strong")
        self.title.setFixedWidth(92)
        self.device = Combo()
        self.device.setMinimumWidth(190)
        self.device.setMaximumWidth(320)
        self.device.setAccessibleName(tr("{title} device", title=title))
        self.meter = LevelMeter(channels=2, compact=True)
        self.meter.setAccessibleName(tr("{title} level", title=title))
        self.vol = VolumeControl(title)
        self.volume = self.vol.slider
        self.mute = MuteButton(glyph, "mute" if output else "mic_off", title)
        self.fx = FilterButtons(title)
        lay.addWidget(self.icon)
        lay.addWidget(self.title)
        lay.addWidget(self.fx.slot)
        lay.addWidget(self.device)
        lay.addWidget(self.meter, 1)
        lay.addWidget(self.vol)
        lay.addWidget(self.mute)
        lay.addSpacing(-6)
        lay.addWidget(self.fx.add)
        lay.addSpacing(-6)
        lay.addWidget(self.fx.more)
        self.vol.changed.connect(self.volumeChanged.emit)
        self.mute.clicked.connect(self._clicked)
        self.device.activated.connect(lambda i: self.deviceChanged.emit(self.device.itemData(i) or ""))
        theme.notifier.changed.connect(self._paint_icon)
        self._paint_icon()

    @property
    def quiet(self) -> bool:
        """Nothing of it in recordings now: muted, or not recorded at all."""
        return self.mute.isChecked() or self.mute.off

    @property
    def has_filters(self) -> bool:
        return self.fx.count > 0

    def _paint_icon(self):
        on = not self.quiet
        self.icon.setPixmap(theme.icon(self.glyph if on else ("mute" if self.output else "mic_off"), "dim" if on else "auto")
                            .pixmap(18, 18))

    def _clicked(self, checked: bool):
        if self.mute.off:
            self.mute.set_muted(False)
            self.recordWanted.emit()
            return
        self._shown()
        self.muteToggled.emit(checked)

    def _shown(self):
        if self.quiet:
            self.meter.clear()
        self._paint_icon()

    def set_muted(self, muted: bool):
        self.mute.set_muted(muted)
        self._shown()

    def set_recorded(self, on: bool):
        """Recorded at all (Settings › Sound). Its device and volume can still be chosen while it's only muted."""
        self.mute.off = not on
        self.mute.paint()
        for w in (self.device, self.vol):
            w.setEnabled(on)
        self._shown()

    def fill(self, devices, current: str):
        self.device.blockSignals(True)
        self.device.clear()
        d = next((x for x in devices if x.default), None)
        self.device.addItem(tr("Default: {name}", name=d.name) if d else tr("Default"), "")
        for x in devices:
            self.device.addItem(x.name, x.id)
        i = self.device.findData(current)
        self.device.setCurrentIndex(max(0, i))
        self.device.setToolTip(self.device.currentText())
        self.device.blockSignals(False)


class ProgramRow(QWidget):
    """A program under PC sound: its icon and name, how loud it is in recordings now, its volume there, muted or not."""
    volumeChanged = Signal(str, int)        # program file, %
    toggled = Signal(str, bool)             # program file, heard in recordings (not muted)
    forget = Signal(str)
    NAME_W = 150 - SLOT

    def __init__(self, exe: str, name: str, path: str):
        super().__init__()
        self.exe = exe
        lay = QHBoxLayout(self)
        lay.setContentsMargins(30, 0, 0, 0)
        lay.setSpacing(10)
        self.icon = QLabel()
        self.icon.setFixedSize(16, 16)
        ic = QFileIconProvider().icon(QFileInfo(path)) if path and os.path.exists(path) else None
        self.icon.setPixmap((ic if ic is not None and not ic.isNull() else theme.icon("apps", "dim")).pixmap(16, 16))
        self.name = theme.label("", "Body")
        self.name.setFixedWidth(self.NAME_W)
        self.name.setText(self.name.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, self.NAME_W))
        self.name.setToolTip(f"{name} ({exe})")
        self.meter = LevelMeter(channels=2, compact=True)
        self.meter.setAccessibleName(tr("{name} level in recordings", name=name))
        self.meter.setToolTip(tr("How loud {name} is in recordings, at the volume chosen", name=name))
        self.state = theme.label("", "Caption", "dim")
        self.vol = VolumeControl(name, tr("{name} in recordings and clips", name=name))
        self.volume = self.vol.slider
        self.mute = MuteButton("volume", "mute", name, tr("left out of recordings and clips; what you hear doesn't change"))
        self.fx = FilterButtons(name)
        self.title = name
        self.can_forget = False                     # turned up, down, muted or added here: Forget is in its ⋯ menu
        lay.addWidget(self.icon)
        lay.addWidget(self.name)
        lay.addWidget(self.fx.slot)
        lay.addStretch(1)
        lay.addWidget(self.meter, 1000)                 # all the room up to PC sound's width, the stretch the rest
        lay.addWidget(self.state, 1000)
        self.set_meter_width(120)
        lay.addWidget(self.vol)
        lay.addWidget(self.mute)
        lay.addSpacing(-6)
        lay.addWidget(self.fx.add)
        lay.addSpacing(-6)
        lay.addWidget(self.fx.more)
        self.state.hide()
        self.vol.changed.connect(lambda v: self.volumeChanged.emit(self.exe, v))
        self.mute.clicked.connect(lambda muted: self._on(not muted))

    def _on(self, on: bool):
        self._shown_on(on)
        self.toggled.emit(self.exe, on)

    def _shown_on(self, on: bool):
        if not on:
            self.meter.clear()

    def set_volume(self, v: int):
        if self.vol.dragging or self.vol.value == v:
            return
        self.vol.set_value(v)

    def set_on(self, on: bool):
        if self.mute.isChecked() == (not on):
            return
        self.mute.set_muted(not on)
        self._shown_on(on)

    def set_meter_width(self, w: int):
        """PC sound's meter width as the most, not the least: a fixed width would keep the Sound card from narrowing
        with its window."""
        for x in (self.meter, self.state):
            x.setMinimumWidth(min(w, 60))
            x.setMaximumWidth(w)

    def set_running(self, running: bool):
        """A program that isn't running: "Not running" where its meter is."""
        self.meter.setVisible(running)
        self.state.setVisible(not running)
        self.state.setText("" if running else tr("Not running"))

    def show_level(self, m, gain: float):
        """m: its level (audio.Meter) or None; gain: its volume in recordings, 1.0 as it is."""
        if m is None or gain <= 0 or self.mute.isChecked():
            if self.meter.active:
                self.meter.clear()
            return
        g = 20 * math.log10(gain)
        self.meter.set_levels((m.peak[0] + g, m.peak[1] + g), (m.rms[0] + g, m.rms[1] + g), max(m.peak) + g >= 0)


class ProgramsBox(QWidget):
    """Under PC sound: the programs that play sound, found on their own, each with its volume in recordings and clips
    (what you hear stays as it is). One that doesn't show up can be added by hand."""

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        head = QHBoxLayout()
        head.setContentsMargins(30, 0, 0, 0)
        head.setSpacing(8)
        head.addWidget(theme.label(tr("Programs"), "Caption", "dim"))
        head.addStretch(1)
        self.add_btn = button(tr("Add a program"), "link")
        self.add_btn.setToolTip(tr("A program that plays sound but isn't in the list"))
        self.add_btn.clicked.connect(self._add_menu)
        head.addWidget(self.add_btn)
        lay.addLayout(head)
        self.rows_lay = QVBoxLayout()
        self.rows_lay.setContentsMargins(0, 0, 0, 0)
        self.rows_lay.setSpacing(2)
        lay.addLayout(self.rows_lay)
        self.note = theme.label("", "Caption", "dim")
        self.note.setWordWrap(True)
        self.note.setContentsMargins(30, 0, 0, 0)
        lay.addWidget(self.note)
        self.rows: dict[str, ProgramRow] = {}
        self._seen: dict[str, tuple[str, str, str]] = {}    # played sound while Hindsight runs: exe, name, file
        self._running: dict[str, audio.AppSound] = {}
        self._pending: dict[str, dict] = {}            # program file (lower case) -> {"volume": %, "on": bool} to save
        self._save = QTimer(self, singleShot=True, interval=150, timeout=self._save_now)
        self._timer = QTimer(self, interval=2000, timeout=self.refresh)
        self.can_mix = audio.mixing_possible()
        self._levels: audio.ProgramLevels | None = None     # open while the meters can be seen
        self._meter_w = 120
        self.engine = None                              # (set by the page: the Filters window's meter)
        settings.changed.connect(lambda k: k == "app_volumes" and self.refresh(look=False))
        settings.changed.connect(lambda k: k == "sound_filters" and self._filters_changed())

    def set_meter_width(self, w: int):
        """As wide as PC sound's meter above them."""
        if w != self._meter_w:
            self._meter_w = w
            for row in self.rows.values():
                row.set_meter_width(w)

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()
        self._timer.start()
        self._meters(True)

    def hideEvent(self, e):
        super().hideEvent(e)
        self._timer.stop()
        self._meters(False)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.Type.EnabledChange:
            self._meters(self.isVisible())

    def _meters(self, on: bool):
        on = on and self.isEnabled() and self.can_mix
        if on and self._levels is None:
            self._levels = audio.ProgramLevels()
        elif not on and self._levels is not None:
            self._levels.close()
            self._levels = None
            for row in self.rows.values():
                row.meter.clear()

    def show_levels(self):
        """Each program's meter (the Capture page's meter tick)."""
        if self._levels is None:
            return
        lv = self._levels.levels()
        saved = self._saved()
        for k, row in self.rows.items():
            e = saved.get(k, {})
            gain = 0.0 if e.get("on", True) is False else float(e.get("volume", 100)) / 100.0
            row.show_level(lv.get(k), gain)

    def _saved(self) -> dict[str, dict]:
        return {str(a.get("exe", "")).lower(): a for a in self.s["app_volumes"] or []}

    def refresh(self, look: bool = True):
        if look:
            sessions = audio.app_sessions()
            self._running = {a.exe.lower(): a for a in sessions}
            for k in [k for k in self._seen if k not in self._running]:
                del self._seen[k]                       # it closed
            for a in sessions:
                if a.playing and a.exe.lower() not in self._seen:
                    self._seen[a.exe.lower()] = (a.exe, a.name, audio.exe_path(a.pid))
        saved = self._saved()
        wanted = list(saved) + [k for k in self._seen if k not in saved]
        for k in [k for k in self.rows if k not in wanted]:
            row = self.rows.pop(k)
            self.rows_lay.removeWidget(row)
            row.deleteLater()
        for k in wanted:
            e = saved.get(k)
            exe, name, path = (e["exe"], e.get("name") or e["exe"], e.get("path", "")) if e else self._seen[k]
            row = self.rows.get(k)
            if row is None:
                if not path and k in self._running:
                    path = audio.exe_path(self._running[k].pid)
                row = ProgramRow(exe, name, path)
                row.set_meter_width(self._meter_w)
                row.volumeChanged.connect(self._volume)
                row.toggled.connect(self._toggled)
                row.forget.connect(self._forget)
                row.fx.add.setMenu(filters_dialog.add_menu(row, lambda kind, r=row: self._add_filter(r, kind)))
                row.fx.more.clicked.connect(lambda _=False, r=row: self._more(r))
                row.fx.sign.clicked.connect(lambda _=False, r=row: filters_dialog.open_filters(
                    self, self.s, self.engine, filters.app_source(r.exe), r.title))
                row.setEnabled(self.can_mix)
                self.rows[k] = row
                self.rows_lay.addWidget(row)
            if k not in self._pending:
                row.set_volume(int(e.get("volume", 100)) if e else 100)
                row.set_on(e.get("on", True) is not False if e else True)
            row.set_running(k in self._running)
            row.can_forget = e is not None
            self.filters_shown(row)
        if not self.can_mix:
            self.note.setText(tr("The sound helper is too old to turn programs up or down. Run setup.ps1 again."))
        elif not self.rows:
            self.note.setText(tr("Programs that play sound show up here, to turn up or down in recordings."))
        else:
            self.note.setText(tr("Their volume in recordings and clips, or muted; what you hear doesn't change. While one is "
                              "turned up, down or muted, Windows' own sounds (notifications) are left out."))

    def _volume(self, exe: str, v: int):
        self._pending.setdefault(exe.lower(), {})["volume"] = v
        self._save.start()

    def _toggled(self, exe: str, on: bool):
        self._pending.setdefault(exe.lower(), {})["on"] = on
        self._save.start()

    def _save_now(self):
        entries = [dict(a) for a in self.s["app_volumes"] or []]
        for k, change in self._pending.items():
            e = next((a for a in entries if str(a.get("exe", "")).lower() == k), None)
            if e is None:
                row = self.rows.get(k)
                exe, name, path = self._seen.get(k, (row.exe if row else k, row.name.toolTip().rsplit(" (", 1)[0]
                                                     if row else k, ""))
                e = {"exe": exe, "name": name, "volume": 100, "on": True, "added": False, "path": path}
                entries.append(e)
            e.update(change)
            if int(e.get("volume", 100)) == 100 and e.get("on", True) is not False and not e.get("added"):
                entries.remove(e)                       # back as it was: nothing to keep
        self._pending.clear()
        self.s.set("app_volumes", entries)

    def filters_shown(self, row: ProgramRow):
        row.fx.show_filters(filters.chain(self.s, filters.app_source(row.exe)))

    def _keep(self, row: ProgramRow):
        """A program given filters stays in the list (added), even while it plays nothing."""
        seen = self._seen.get(row.exe.lower())
        self._add(row.exe, row.title, seen[2] if seen else "")

    def _add_filter(self, row: ProgramRow, kind: str):
        self._keep(row)
        filters_dialog.add_filter(self, self.s, self.engine, filters.app_source(row.exe), row.title, kind)

    def _more(self, row: ProgramRow):
        extra = [(tr("Forget {title}", title=row.title), "close", lambda: self._forget(row.exe))] if row.can_forget else []
        m = filters_dialog.more_menu(self, self.s, self.engine, filters.app_source(row.exe), row.title, extra)
        if extra:
            m.actions()[-1].setToolTip(tr("Back to 100 %, unmuted, no filters"))
            m.setToolTipsVisible(True)
        m.exec(row.fx.more.mapToGlobal(row.fx.more.rect().bottomLeft()))

    def _filters_changed(self):
        saved = self._saved()
        for k, chain in (self.s["sound_filters"] or {}).items():
            exe = k[4:] if k.startswith("app:") else ""
            if exe and chain and exe not in saved and exe in self._seen:
                self._add(*self._seen[exe])             # filters pasted on a program only seen: it stays
        for row in self.rows.values():
            self.filters_shown(row)

    def _forget(self, exe: str):
        self._pending.pop(exe.lower(), None)
        filters.set_chain(self.s, filters.app_source(exe), [])
        self.s.set("app_volumes", [a for a in self.s["app_volumes"] or [] if str(a.get("exe", "")).lower() != exe.lower()])
        row = self.rows.get(exe.lower())
        if row is not None:
            row.set_volume(100)
            row.set_on(True)

    def _add_menu(self):
        """Programs with sound that aren't in the list (those quiet now included), and any program file."""
        m = QMenu(self)
        shown = set(self.rows)
        apps = [a for a in audio.app_sessions() if a.exe.lower() not in shown]
        for a in apps:
            act = m.addAction(tr("{name}\tplaying now", name=a.name) if a.playing else a.name)
            act.triggered.connect(lambda _=False, a=a: self._add(a.exe, a.name, audio.exe_path(a.pid)))
        if not apps:
            none = m.addAction(tr("Every program with sound is in the list"))
            none.setEnabled(False)
        m.addSeparator()
        m.addAction(tr("Choose a program file…")).triggered.connect(self._add_file)
        m.aboutToShow.connect(lambda: theme.round_popup(m))
        m.exec(self.add_btn.mapToGlobal(self.add_btn.rect().bottomLeft()))

    def _add_file(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("The program to turn up or down in recordings"),
                                              os.environ.get("ProgramFiles", ""), tr("Programs (*.exe)"))
        if path:
            exe = os.path.basename(path)
            self._add(exe, audio.app_name(exe, path), os.path.normpath(path))

    def _add(self, exe: str, name: str, path: str):
        entries = [dict(a) for a in self.s["app_volumes"] or []]
        if not any(str(a.get("exe", "")).lower() == exe.lower() for a in entries):
            entries.append({"exe": exe, "name": name, "volume": 100, "added": True, "path": path})
            self.s.set("app_volumes", entries)


def tracks_note(s) -> str:
    """What goes on tracks of its own, in a few words."""
    if not s["separate_tracks"]:
        return tr("Mixed into one track.")
    game, programs = bool(s["game_track"]), bool(s["program_tracks"])
    if game and programs:
        return tr("Each also goes on a track of its own, and so do the game and each program.")
    if game:
        return tr("Each also goes on a track of its own, and so does the game.")
    if programs:
        return tr("Each also goes on a track of its own, and so does each program.")
    return tr("Each also goes on a track of its own.")


class CapturePage(QWidget):
    openClip = Signal(str)
    latestMenu = Signal(str, object)        # a clip's right-click menu: its file, where (the Clips page's menu)
    showClips = Signal()
    showSettings = Signal(str)
    pipRequested = Signal()

    def __init__(self, settings, engine, library, preview=None):
        super().__init__()
        self.setObjectName("page")
        self.settings, self.engine, self.library = settings, engine, library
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
        self._scroll = scroll
        root = QBoxLayout(QBoxLayout.Direction.LeftToRight, body)
        root.setContentsMargins(PAGE_MARGIN, 40 - BAND, PAGE_MARGIN, 24)
        root.setSpacing(16)
        self._root = root
        self._stacked = None                # the side column under the cards (a narrow window), or beside them
        self._fitting = False
        left = QVBoxLayout()
        left.setSpacing(16)
        root.addLayout(left, 1)

        # ---- heading
        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.heading = theme.label(tr("Ready to capture"), "Title")
        self.subheading = theme.label("", "Body", "dim")
        self.subheading.setWordWrap(True)
        titles.addWidget(self.heading)
        titles.addWidget(self.subheading)
        head.addLayout(titles, 1)
        self.badge = Badge("", "dim")
        head.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        left.addLayout(head)

        # ---- the first time only: what the keys do and where clips go, until "Got it"
        self.welcome = self._welcome_card()
        left.addWidget(self.welcome)

        # ---- the two big cards
        row = QHBoxLayout()
        row.setSpacing(16)
        left.addLayout(row)

        # instant replay
        rc, rl = card()
        top = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(theme.icon("replay", "accent").pixmap(20, 20))
        self._replay_icon = ic
        top.addWidget(ic)
        top.addWidget(theme.label(tr("Instant replay"), "Subtitle"))
        top.addStretch(1)
        self.replay_switch = ToggleSwitch(name=tr("Instant replay"))
        top.addWidget(self.replay_switch)
        rl.addLayout(top)
        line = QHBoxLayout()
        line.setSpacing(6)
        line.addWidget(theme.label(tr("Keeps the last"), "Body", "dim"))
        self.replay_len = Combo()
        for s, t in REPLAY_LENGTHS + [(-1, tr("Custom…"))]:
            self.replay_len.addItem(t, s)
        self.replay_len.setAccessibleName(tr("How much instant replay keeps"))
        line.addWidget(self.replay_len)
        self.replay_custom = DurationSpin()
        self.replay_custom.setFixedWidth(92)
        self.replay_custom.setAccessibleName(tr("Custom length, in minutes and seconds"))
        self.replay_custom.setToolTip(tr("Minutes and seconds (2:30), or hours (1:00:00)"))
        self.replay_custom.hide()
        line.addWidget(self.replay_custom)
        line.addWidget(theme.label(tr("ready to save."), "Body", "dim"))
        line.addStretch(1)
        rl.addLayout(line)
        self.buffer = BufferBar()
        rl.addWidget(self.buffer)
        self.buffer_text = theme.label(tr("Off"), "Caption", "dim")
        self.buffer_text.setWordWrap(True)
        self.buffer_text.setFont(look.tabular("Caption"))
        rl.addWidget(self.buffer_text)
        rl.addStretch(1)
        act = QHBoxLayout()
        self.save_btn = accent_button(tr("Save clip"))
        self.save_btn.setIcon(theme.icon("download", "onAccent"))
        act.addWidget(self.save_btn)
        self.save_keys = keycap(settings["hotkey_save"])
        act.addWidget(self.save_keys)
        act.addStretch(1)
        rl.addLayout(act)
        row.addWidget(rc, 1)

        # recording
        kc, kl = card()
        top = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(theme.icon("video", "dim").pixmap(20, 20))
        self._rec_icon = ic
        top.addWidget(ic)
        top.addWidget(theme.label(tr("Recording"), "Subtitle"))
        top.addStretch(1)
        self.rec_badge = Badge("", "bad")
        self.rec_badge.hide()
        top.addWidget(self.rec_badge)
        kl.addLayout(top)
        mid = QHBoxLayout()
        mid.setSpacing(14)
        self.rec_btn = RoundAction("record")
        self.rec_btn.set_kind("record")
        mid.addWidget(self.rec_btn)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.rec_time = QLabel("0:00")
        self.rec_time.setFont(look.tabular("Display"))
        self.rec_info = theme.label(tr("Records until you stop it."), "Body", "dim")
        self.rec_info.setWordWrap(True)                 # what it has recorded and the timer, in any language
        col.addStretch(1)
        col.addWidget(self.rec_time)
        col.addWidget(self.rec_info)
        col.addStretch(1)
        mid.addLayout(col, 1)
        kl.addLayout(mid)
        kl.addStretch(1)
        act = QHBoxLayout()
        act.setSpacing(6)
        self.rec_keys = keycap(settings["hotkey_record"])
        self.rec_hint = theme.label(tr("Start or stop"), "Caption", "dim")
        show_if(self.rec_hint, bool(hotkeys.split(settings["hotkey_record"])))
        act.addWidget(self.rec_hint)
        act.addWidget(self.rec_keys)
        act.addStretch(1)
        self.sound_btn = button(tr("Sound only"), "ghost", "wave")
        self.sound_btn.setAccessibleName(tr("Record sound only"))
        self.pause_btn = button(tr("Pause"), "ghost", "pause")
        self.pause_btn.setAccessibleName(tr("Pause recording"))
        self.marker_btn = button(tr("Mark"), "ghost", "flag")
        self.marker_btn.setToolTip(theme.tip(tr("Mark a moment to find it later"), hotkeys.tip(settings, "hotkey_marker")))
        self.shot_btn = button(tr("Screenshot"), "ghost", "camera")
        self.shot_btn.setToolTip(theme.tip(tr("Save a picture of the screen"), hotkeys.tip(settings, "hotkey_screenshot")))
        self.timer_btn = button(tr("Timer"), "ghost", "stopwatch")
        self.timer_btn.setAccessibleName(tr("Record on a timer"))
        self.timer_btn.setToolTip(tr("Record for a set time, or start at a time"))
        self.timer_btn.clicked.connect(self._timer_menu)
        self.marker_btn.setAccessibleName(tr("Mark a moment"))
        self.shot_btn.setAccessibleName(tr("Take a screenshot"))
        self.tools = ToolStrip(6)
        for b in (self.timer_btn, self.sound_btn, self.pause_btn, self.marker_btn, self.shot_btn):
            self.tools.add(b)
        act.addWidget(self.tools)
        kl.addLayout(act)
        row.addWidget(kc, 1)
        self._big_cards = (rc, kc)          # half the row each: wide enough for their words (_fit_page)

        # ---- what's captured
        sc, sl = card(spacing=12)
        top = QHBoxLayout()
        top.addWidget(theme.label(tr("What's captured"), "Strong"))
        top.addStretch(1)
        self.frames_badge = Badge(tr("Frames lost"), "warn")       # the encoder can't keep up (Engine._check_frames)
        self.frames_badge.hide()
        top.addWidget(self.frames_badge)
        self.encoder_text = theme.label("", "Caption", "dim")
        top.addWidget(self.encoder_text)
        sl.addLayout(top)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        self.source_kind = Segmented([tr("Screen"), tr("Window"), tr("Every screen"), tr("Capture card")],
                                     icons=["monitor", "window", "screens", "game"])
        self.source_kind.setFixedWidth(480)
        self.source_kind.setAccessibleName(tr("What to capture"))
        self.source = Combo()
        self.source.setAccessibleName(tr("Screen or window to capture"))
        self.source.setMinimumWidth(260)
        self.refresh_btn = theme.icon_button("refresh", tr("Look for windows again"))
        self.part_btn = theme.icon_button("crop", tr("Choose the part of the screen again"))
        self.part_btn.hide()
        self._chooser = None                    # the veils a part of the screen is drawn on
        self._cards: list[str] | None = None    # capture cards found (None: not looked for yet)
        srow = QHBoxLayout()
        srow.setSpacing(8)
        srow.addWidget(self.source_kind)
        srow.addWidget(self.source, 1)
        srow.addWidget(self.part_btn)
        srow.addWidget(self.refresh_btn)
        sl.addLayout(srow)
        vrow = QHBoxLayout()
        vrow.setSpacing(8)
        self.resolution = Combo()
        for key, text in RESOLUTIONS:
            self.resolution.addItem(text, key)
        self.resolution.setAccessibleName(tr("Resolution"))
        self._custom_name()
        self.fps = Combo()
        self._fill_fps()
        self.fps.setAccessibleName(tr("Frames per second"))
        self.quality = Combo()
        for key, text in QUALITY:
            self.quality.addItem(tr("{quality} quality", quality=text), key)
        self.quality.setAccessibleName(tr("Quality"))
        self.cursor_switch = ToggleSwitch(name=tr("Show the pointer"))
        vrow.addWidget(theme.label(tr("Size"), "Body", "dim"))
        vrow.addWidget(self.resolution)
        vrow.addSpacing(6)
        vrow.addWidget(self.fps)
        vrow.addSpacing(6)
        vrow.addWidget(self.quality)
        vrow.addStretch(1)
        vrow.addWidget(theme.label(tr("Pointer"), "Body", "dim"))
        vrow.addWidget(self.cursor_switch)
        sl.addLayout(vrow)
        # leave out overlays: while a game fills the screen, only the game's own window is recorded
        orow = QHBoxLayout()
        orow.setSpacing(8)
        otext = QVBoxLayout()
        otext.setSpacing(0)
        otext.addWidget(theme.label(tr("Leave out overlays"), "Body"))
        self.overlay_text = theme.label("", "Caption", "dim")
        self.overlay_text.setWordWrap(True)
        otext.addWidget(self.overlay_text)
        orow.addLayout(otext, 1)
        self.overlay_switch = ToggleSwitch(name=tr("Leave out overlays"))
        orow.addWidget(self.overlay_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        sl.addLayout(orow)
        # Hindsight's own windows: left out of captures unless this is on
        hrow = QHBoxLayout()
        hrow.setSpacing(8)
        htext = QVBoxLayout()
        htext.setSpacing(0)
        htext.addWidget(theme.label(tr("Record Hindsight's windows"), "Body"))
        self.self_text = theme.label("", "Caption", "dim")
        self.self_text.setWordWrap(True)
        htext.addWidget(self.self_text)
        hrow.addLayout(htext, 1)
        self.self_switch = ToggleSwitch(name=tr("Record Hindsight's windows"))
        hrow.addWidget(self.self_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        sl.addLayout(hrow)
        left.addWidget(sc)

        # ---- sound
        ac, al = card(spacing=12)
        top = QHBoxLayout()
        top.addWidget(theme.label(tr("Sound"), "Strong"))
        top.addStretch(1)
        self.tracks_text = theme.label("", "Caption", "dim")
        top.addWidget(self.tracks_text)
        al.addLayout(top)
        self.sys_row = SoundRow("volume", "PC sound", True)
        self.mic_row = SoundRow("mic", "Microphone", False)
        al.addWidget(self.sys_row)
        self.programs = ProgramsBox(settings)
        self.programs.engine = engine
        al.addWidget(self.programs)
        self.sys_row.meter.installEventFilter(self)
        al.addWidget(self.mic_row)
        mrow = QHBoxLayout()
        mrow.setContentsMargins(30, 0, 0, 0)
        mrow.setSpacing(8)
        self.mic_note = theme.label("", "Caption", "dim")
        self.mic_note.setWordWrap(True)
        mrow.addWidget(self.mic_note, 1)
        self.mic_note_btn = button("", "link")
        mrow.addWidget(self.mic_note_btn)
        self.mic_note_box = QWidget()
        self.mic_note_box.setLayout(mrow)
        al.addWidget(self.mic_note_box)
        # the second microphone and the capture card's sound, while they're recorded (switched on in Settings)
        self.mic2_row = SoundRow("mic", "Mic 2", False)
        self.mic2_row.title.setToolTip(tr("The second microphone (Settings › Sound)"))
        self.card_row = SoundRow("game", "Capture card", False)
        self.card_row.title.setToolTip(tr("The capture card's sound (Settings › Capture card)"))
        al.addWidget(self.mic2_row)
        al.addWidget(self.card_row)
        self.fx_rows = {"system": self.sys_row, "mic": self.mic_row, "mic2": self.mic2_row, "card": self.card_row}
        left.addWidget(ac)
        left.addStretch(1)

        # ---- latest clips
        right = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        right.setSpacing(16)
        root.addLayout(right)
        root.addStretch(0)                  # under the side column when it's under the cards (_fit_page)
        self._left, self._right = left, right
        # ---- the preview
        self.preview_card = None
        if preview is not None:
            pc, pl = card(margins=(12, 12, 12, 12), spacing=8)
            top = QHBoxLayout()
            top.addWidget(theme.label(tr("Preview"), "Strong"))
            top.addStretch(1)
            self.size_btn = theme.icon_button("expand", "", 16)
            self.size_btn.clicked.connect(lambda: self._set("preview_large", not self.settings["preview_large"]))
            top.addWidget(self.size_btn)
            self.pip_btn = theme.icon_button("pip", "", 16, checkable=True)
            self.pip_btn.setAccessibleName(tr("Picture in picture"))
            self.pip_btn.clicked.connect(lambda: self.pipRequested.emit())
            top.addWidget(self.pip_btn)
            pl.addLayout(top)
            self.preview_view = PreviewView(preview, radius=6)
            self.preview_view.setFixedHeight(SMALL_PREVIEW[1])
            self.preview_view.setToolTip(tr("What's being captured. Hindsight's own windows are left out."))
            pl.addWidget(self.preview_view)
            right.addWidget(pc)
            self.preview_card = pc
            pc.installEventFilter(self)
            self._shape = None
            preview.frame.connect(self._picture_shape)
            pc.setVisible(bool(settings["preview"]))
            self._pip_tip()
            self._place_preview()
        lc, ll = card(margins=(12, 14, 12, 12), spacing=8)
        self.latest_card = lc
        top = QHBoxLayout()
        top.addWidget(theme.label(tr("Latest"), "Strong"))
        top.addStretch(1)
        self.all_btn = button(tr("See all"), "link")
        top.addWidget(self.all_btn)
        ll.addLayout(top)
        self.latest = QListWidget()
        self.latest.setObjectName("clipList")
        self.latest.setIconSize(QSize(96, 54))
        self.latest.setFrameShape(QFrame.Shape.NoFrame)
        self.latest.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.latest.setSpacing(2)
        ll.addWidget(self.latest, 1)
        self.latest_empty = theme.label(tr("Clips and recordings you save show up here."), "Body", "dim")
        self.latest_empty.setWordWrap(True)
        self.latest_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ll.addWidget(self.latest_empty, 1)
        right.addWidget(lc, 1)

        # ---- wiring
        self._load_settings()
        self.replay_switch.toggled.connect(self._toggle_replay)
        self.replay_len.activated.connect(self._replay_pick)
        self.replay_custom.valueChanged.connect(lambda v: self._set("replay_seconds", int(v)))
        self.pause_btn.clicked.connect(lambda: self.engine.toggle_pause())
        self.mic_note_btn.clicked.connect(self._mic_note_action)
        self.save_btn.clicked.connect(lambda: self.engine.save_clip())
        self.rec_btn.clicked.connect(self._toggle_record)
        self.sound_btn.clicked.connect(lambda: self.engine.start_recording(sound_only=True))
        self.marker_btn.clicked.connect(lambda: self.engine.add_marker())
        self.shot_btn.clicked.connect(lambda: self.engine.screenshot())
        self.source_kind.changed.connect(self._source_kind)
        self.source.activated.connect(self._source_pick)
        self.refresh_btn.clicked.connect(lambda: self.fill_sources(look_again=True))
        self.part_btn.clicked.connect(self._choose_part)
        self.resolution.activated.connect(lambda i: self._set("resolution", self.resolution.itemData(i)))
        self.fps.activated.connect(lambda i: self._set("fps", self.fps.itemData(i)))
        self.quality.activated.connect(lambda i: self._set("quality", self.quality.itemData(i)))
        self.cursor_switch.toggled.connect(lambda on: self._set("cursor", on))
        self.overlay_switch.toggled.connect(lambda on: self._set("game_only", on))
        self.self_switch.toggled.connect(lambda on: self._set("hide_from_capture", not on))
        # mute buttons: silence on the track, never a new capture; recording a sound at all is Settings › Sound
        self.sys_row.muteToggled.connect(lambda m: self.settings.set("system_muted", m))
        self.mic_row.muteToggled.connect(lambda m: self.settings.set("mic_muted", m))
        self.sys_row.recordWanted.connect(lambda: self._change({"system_audio": True, "system_muted": False}))
        self.mic_row.recordWanted.connect(lambda: self._change({"mic": True, "mic_muted": False}))
        self.sys_row.volumeChanged.connect(lambda v: self.settings.set("system_volume", v))
        self.mic_row.volumeChanged.connect(lambda v: self.settings.set("mic_volume", v))
        self.sys_row.deviceChanged.connect(lambda d: self._set("system_device", d))
        self.mic_row.deviceChanged.connect(lambda d: self._set("mic_device", d))
        self.mic2_row.muteToggled.connect(lambda m: self.settings.set("mic2_muted", m))
        self.card_row.muteToggled.connect(lambda m: self.settings.set("card_muted", m))
        self.mic2_row.volumeChanged.connect(lambda v: self.settings.set("mic2_volume", v))
        self.card_row.volumeChanged.connect(lambda v: self.settings.set("card_volume", v))
        self.mic2_row.deviceChanged.connect(lambda d: d and self._set("mic2_device", d))
        self.card_row.deviceChanged.connect(lambda d: d and self._set("card_audio", d))
        for src, row in self.fx_rows.items():
            self._filter_buttons(row, src)
        self.all_btn.clicked.connect(self.showClips.emit)
        self.latest.itemActivated.connect(lambda it: self.openClip.emit(it.data(Qt.ItemDataRole.UserRole)))
        self.latest.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.latest.customContextMenuRequested.connect(self._latest_menu)
        self.hidden_paths = lambda: set()           # deleted, waiting for the Recycle Bin (the window sets it)
        self.latest.itemClicked.connect(lambda it: self.openClip.emit(it.data(Qt.ItemDataRole.UserRole)))
        engine.stateChanged.connect(self.update_state)
        settings.changed.connect(self._setting_changed)
        if library is not None:
            library.changed.connect(self.fill_latest)
        self._tick = QTimer(self, interval=33, timeout=self._levels)
        self._slow = QTimer(self, interval=500, timeout=self.update_state)
        self.update_state()
        self.fill_latest()
        self._fit_page(force=True)
        scroll.viewport().installEventFilter(self)

    # ---------------------------------------------------------------- settings in and out
    def _load_settings(self):
        s = self.settings
        self.replay_switch.blockSignals(True)
        self.replay_switch.setChecked(self.engine.replay_active or self.engine.replay_starting)
        self.replay_switch.blockSignals(False)
        self._replay_show()
        self.source_kind.set_current(KINDS.get(s["source"], 0), animate=False)
        self.resolution.setCurrentIndex(max(0, self.resolution.findData(s["resolution"])))
        self.fps.setCurrentIndex(max(0, self.fps.findData(s["fps"])))
        self.quality.setCurrentIndex(max(0, self.quality.findData(s["quality"])))
        self.cursor_switch.setChecked(bool(s["cursor"]))
        self.overlay_switch.setChecked(bool(s["game_only"]))
        self._overlay_state()
        self.self_switch.setChecked(not s["hide_from_capture"])
        self._self_state()
        self._sys_state()
        for row, key in ((self.sys_row, "system"), (self.mic_row, "mic"), (self.mic2_row, "mic2"), (self.card_row, "card")):
            row.vol.set_value(int(s[f"{key}_volume"]))
        self._more_state()
        self._filters_shown()
        self.fill_sources()
        self.fill_devices()
        self._mic_state()

    def _set(self, key, value):
        self._change({key: value})

    def _change(self, changes: dict) -> bool:
        """Changes settings, after asking if instant replay would start over (and lose what it holds); declined, the
        page shows the settings as they are."""
        if all(self.settings[k] == v for k, v in changes.items()):
            return True
        if not replay_guard.allowed(self, self.engine, self.settings, changes):
            QTimer.singleShot(0, self._load_settings)
            return False
        for k, v in changes.items():
            self.settings.set(k, v)
        return True

    def _custom_name(self):
        """Custom shows its own size here (set in Settings › Video › Size)."""
        from .engine import custom_size
        i = self.resolution.findData("custom")
        size = custom_size(self.settings["custom_size"])
        if i >= 0 and size:
            self.resolution.setItemText(i, f"{size[0]} × {size[1]}")
            self.resolution.setItemData(i, tr("A size of your own, set in Settings › Video › Size"),
                                        Qt.ItemDataRole.ToolTipRole)

    def _welcome_card(self) -> QFrame:
        f, lay = card((16, 14, 16, 14), 10)
        top = QHBoxLayout()
        top.setSpacing(10)
        ic = QLabel()
        ic.setPixmap(theme.icon("info", "accent").pixmap(20, 20))
        top.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(4)
        words.addWidget(theme.label(tr("Welcome to Hindsight"), "Subtitle"))
        self.welcome_text = theme.label("", "Body", "dim")
        self.welcome_text.setWordWrap(True)
        words.addWidget(self.welcome_text)
        top.addLayout(words, 1)
        lay.addLayout(top)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        keys = button(tr("Change keys"), "ghost")
        keys.clicked.connect(lambda: self.showSettings.emit("keys"))
        done = button(tr("Got it"))
        done.clicked.connect(self._welcome_done)
        buttons.addWidget(keys)
        buttons.addWidget(done)
        lay.addLayout(buttons)
        # new: never told (first_run) and nothing saved yet; someone who has clips already knows Hindsight
        new = bool(self.settings["first_run"]) and (self.library is None or not self.library.latest(1))
        if self.settings["first_run"] and not new:
            self.settings.set("first_run", False)
        if not new:
            f.hide()
        elif self.library is not None:              # the clips are found a moment later, and a first clip is saved
            self.library.changed.connect(lambda *_: self.library.latest(1) and self.welcome.isVisible()
                                         and self._welcome_done())
        self._welcome_words()
        return f

    def _welcome_words(self):
        s = self.settings
        secs = int(s["replay_seconds"])
        length = trn("{n} minute", "{n} minutes", secs // 60) if secs >= 60 and secs % 60 == 0 else \
            trn("{n} second", "{n} seconds", secs)
        save, rec = hotkeys.tip(s, "hotkey_save"), hotkeys.tip(s, "hotkey_record")
        first = (tr("Instant replay keeps the last {length} while Hindsight runs; {save} saves them as a clip.",
                    length=length, save=save) if s["replay_on_start"] else
                 tr("Turn on instant replay to keep the last {length}; then {save} saves them as a clip.", length=length,
                    save=save))
        self.welcome_text.setText(first + " " + tr("{rec} records until you press it again. Everything you save is in "
                                                   "{folder} and under Clips.", rec=rec,
                                                   folder=str(s.output_folder())))

    def _welcome_done(self):
        self.settings.set("first_run", False)
        self.welcome.hide()

    def _setting_changed(self, key):
        if key in ("replay_seconds", "replay_on_start", "hotkey_save", "hotkey_record", "folder") and \
                self.welcome.isVisible():
            self._welcome_words()
        if key == "custom_size":
            self._custom_name()
        if key in ("hotkey_save", "hotkey_record", "hotkey_marker", "hotkey_screenshot"):
            set_keycap(self.save_keys, self.settings["hotkey_save"])
            set_keycap(self.rec_keys, self.settings["hotkey_record"])
            show_if(self.rec_hint, bool(hotkeys.split(self.settings["hotkey_record"])))
            self.marker_btn.setToolTip(theme.tip(tr("Mark a moment to find it later"), hotkeys.tip(self.settings, "hotkey_marker")))
            self.shot_btn.setToolTip(theme.tip(tr("Save a picture of the screen"), hotkeys.tip(self.settings, "hotkey_screenshot")))
        if key in ("replay_seconds", "separate_tracks", "game_track", "program_tracks", "encoder", "codec", "container"):
            self.update_state()
        if key == "replay_seconds":
            self._replay_show()
        # changed on the settings page: show it here too
        combos = {"resolution": self.resolution, "fps": self.fps, "quality": self.quality}
        if key in ("monitor", "source", "layout") and self.settings["fps"] == 0:
            self._fill_fps()                            # native: the rate of the screen that's captured now
        if key in combos:
            combos[key].setCurrentIndex(max(0, combos[key].findData(self.settings[key])))
        elif key == "cursor":
            self.cursor_switch.setChecked(bool(self.settings["cursor"]))
        elif key == "game_only":
            self.overlay_switch.setChecked(bool(self.settings["game_only"]))
        elif key == "hide_from_capture":
            self.self_switch.setChecked(not self.settings["hide_from_capture"])
            self._self_state()
            if self.settings["source"] == "window":
                self.fill_sources()                     # Hindsight's windows in the list, or not
        elif key == "preview" and self.preview_card is not None:
            self.preview_card.setVisible(bool(self.settings["preview"]))
            self._fit_page(force=True)
        elif key == "preview_large" and self.preview_card is not None:
            self._place_preview()
        elif key == "layout" and self.settings["source"] == "screens":
            self.source.setCurrentIndex(max(0, self.source.findData(self.settings["layout"])))
        elif key == "source":
            want = KINDS.get(self.settings["source"], 0)
            if want != self.source_kind.current:
                self.source_kind.set_current(want)
            self.fill_sources()
        elif key in ("region", "card_device"):
            self.fill_sources()
        elif key == "hotkey_pip" and self.preview_card is not None:
            self._pip_tip()
        if key in ("source", "game_only"):
            self._overlay_state()
        if key in ("mic_muted", "ptt", "ptt_key", "mic", "hotkey_mute"):
            self._mic_state()
        elif key in ("system_audio", "system_muted"):
            self._sys_state()
        elif key in ("system_device", "mic_device", "mic2_device", "card_audio"):
            self.fill_devices()
        if key in ("mic2", "mic2_device", "mic2_muted", "source", "card_device", "card_sound", "card_audio", "card_muted"):
            self._more_state()
        elif key in ("system_volume", "mic_volume", "mic2_volume", "card_volume"):
            row = {"system_volume": self.sys_row, "mic_volume": self.mic_row, "mic2_volume": self.mic2_row,
                   "card_volume": self.card_row}[key]
            if not row.vol.dragging and row.vol.value != int(self.settings[key]):
                row.vol.set_value(int(self.settings[key]))
        elif key == "sound_filters":
            self._filters_shown()

    def fill_sources(self, look_again: bool = False):
        self.source.clear()
        self.part_btn.setVisible(self.source_kind.current == 0 and self.settings["source"] == "region")
        if self.source_kind.current == 3:               # a capture card
            self.refresh_btn.show()
            self.refresh_btn.setToolTip(tr("Look for capture cards again"))
            self.source.setAccessibleName(tr("Capture card"))
            if self._cards is None or look_again:
                self._look_for_cards()
            cur = self.settings["card_device"] or ""
            names = list(self._cards or [])
            if cur and cur not in names:
                names.append(cur)
            if not names:
                self.source.addItem(tr("Looking for capture cards…") if self._cards is None else
                                    tr("No capture card was found"), None)
            else:
                self.source.addItem(tr("Choose the capture card"), None)
            for n in names:
                gone = self._cards is not None and n not in self._cards
                self.source.addItem(theme.icon("game"), n + (tr(" (not found)") if gone else ""), n)
            self.source.setCurrentIndex(max(0, self.source.findData(cur)) if cur else 0)
            self.source.setToolTip(tr("Its picture and sound: Settings › Capture card"))
            return
        self.refresh_btn.setToolTip(tr("Look for windows again"))
        if self.source_kind.current == 2:               # every screen: how they're put together
            self.refresh_btn.hide()
            n = len(sources.monitors())
            for key, text in LAYOUTS:
                self.source.addItem(theme.icon("screens"), text, key)
            self.source.setCurrentIndex(max(0, self.source.findData(self.settings["layout"])))
            self.source.setAccessibleName(tr("How the screens are put together"))
            self.source.setToolTip(tr("Only one screen is connected now: it's recorded on its own.") if n < 2 else
                                   tr("More in Settings › Every screen"))
            return
        self.source.setAccessibleName(tr("Screen or window to capture"))
        if self.source_kind.current == 0:
            self.refresh_btn.hide()
            mons = sources.monitors()
            for i, m in enumerate(mons):
                self.source.addItem(theme.icon("monitor"), m.label, i)
            r = self.engine.region(mons) if self.settings["source"] == "region" else None
            if r is not None:
                name = r[0].friendly or f"screen {mons.index(r[0]) + 1}"
                self.source.addItem(theme.icon("crop"), tr("A part of {name}: {width} × {height}", name=name, width=r[3], height=r[4]), "region")
            self.source.addItem(theme.icon("crop"), tr("A part of a screen…") if r is None else tr("Another part…"), "part")
            if r is not None:
                self.source.setCurrentIndex(self.source.findData("region"))
            else:
                self.source.setCurrentIndex(max(0, min(len(mons) - 1, int(self.settings["monitor"]))))
        else:
            self.refresh_btn.show()
            wins = sources.windows()
            want = self.settings["window_title"]
            for w in wins:
                self.source.addItem(w.icon or theme.icon("window"), w.label, (w.title, w.exe))
            if not wins:
                self.source.addItem(tr("No windows to capture"), None)
            i = next((j for j, w in enumerate(wins) if w.title == want), -1)
            if i < 0:
                i = next((j for j, w in enumerate(wins) if w.exe and w.exe == self.settings["window_exe"]), 0)
            self.source.setCurrentIndex(i)
            if wins and i >= 0:
                self._source_pick(i)
        self.source.setToolTip(self.source.currentText())

    def fill_devices(self):
        from . import audio
        self.sys_row.fill(audio.devices(True), self.settings["system_device"])
        ins = audio.devices(False)
        self.mic_row.fill(ins, self.settings["mic_device"])
        for row, key in ((self.mic2_row, "mic2_device"), (self.card_row, "card_audio")):
            row.fill(ins, self.settings[key])
            row.device.removeItem(0)                    # (they have a device of their own: no "Default")
            i = row.device.findData(self.settings[key])
            row.device.setCurrentIndex(max(0, i))

    def _more_state(self):
        """Mic 2 and the capture card's sound: shown while they're recorded, muted or not."""
        from .engine import _source_on
        s = self.settings
        for row, key in ((self.mic2_row, "mic2"), (self.card_row, "card")):
            on = _source_on(s, key)
            row.setVisible(on)
            row.set_recorded(on)
            row.set_muted(on and bool(s[f"{key}_muted"]))

    # ---------------------------------------------------------------- filters (+ and ⋯ beside each sound)
    def _filter_buttons(self, row, src: str):
        title = filters.SOURCES[src]
        row.fx.add.setMenu(filters_dialog.add_menu(row, lambda kind: filters_dialog.add_filter(
            self, self.settings, self.engine, src, title, kind)))
        row.fx.more.clicked.connect(lambda: self._more(row, src))
        row.fx.sign.clicked.connect(lambda: filters_dialog.open_filters(self, self.settings, self.engine, src, title))

    def _more(self, row, src: str):
        where = "settings:card" if src == "card" else "settings:sound"
        extra = [(tr("Sound settings…") if src != "card" else tr("Capture card settings…"), "settings",
                  lambda: self.window().go_to(where))]
        m = filters_dialog.more_menu(self, self.settings, self.engine, src, filters.SOURCES[src], extra)
        m.exec(row.fx.more.mapToGlobal(row.fx.more.rect().bottomLeft()))

    def _filters_shown(self):
        for src, row in self.fx_rows.items():
            row.fx.show_filters(filters.chain(self.settings, src))

    def _self_state(self):
        self.self_text.setText(
            tr("Off: Hindsight and its preview are left out of recordings, clips and screenshots.") if
            self.settings["hide_from_capture"] else
            tr("Hindsight is recorded like any other window, and can be chosen as the window to capture. The preview "
            "shows itself in itself."))

    def _overlay_state(self):
        src = self.settings["source"]
        self.overlay_switch.setEnabled(src == "screen")
        self.overlay_text.setText(
            tr("A window's capture already leaves them out.") if src == "window" else
            tr("Every screen is recorded whole, with what's on top of it.") if src == "screens" else
            tr("The part of the screen is recorded with what's on top of it.") if src == "region" else
            tr("A capture card has no overlays of this PC's.") if src == "card" else
            tr("While a game fills the screen, only the game's own window is recorded, not overlay windows or "
            "notifications on top of it."))

    def _fill_fps(self):
        self.fps.clear()
        for f, text in fps_items(self.engine):
            self.fps.addItem(text, f)
        self.fps.setCurrentIndex(max(0, self.fps.findData(self.settings["fps"])))

    def _replay_pick(self, i: int):
        v = self.replay_len.itemData(i)
        if v == -1:                                     # Custom…: the field beside it, with the length there is now
            self.replay_custom.blockSignals(True)
            self.replay_custom.setValue(int(self.settings["replay_seconds"]))
            self.replay_custom.blockSignals(False)
            self.replay_custom.show()
            self.replay_custom.setFocus()
            self.replay_custom.selectAll()
        else:
            self._set("replay_seconds", v)

    def _replay_show(self):
        v = int(self.settings["replay_seconds"])
        i = self.replay_len.findData(v)
        custom = i < 0 or (self.replay_custom.isVisible() and self.replay_custom.hasFocus())
        self.replay_len.setCurrentIndex(self.replay_len.count() - 1 if custom else i)
        self.replay_custom.blockSignals(True)
        self.replay_custom.setValue(v)
        self.replay_custom.blockSignals(False)
        show_if(self.replay_custom, custom)

    def _sys_state(self):
        """PC sound: recorded or not (Settings › Sound), muted or not (its button)."""
        s = self.settings
        self.sys_row.set_recorded(bool(s["system_audio"]))
        self.sys_row.set_muted(bool(s["system_audio"]) and bool(s["system_muted"]))
        self.programs.setEnabled(bool(s["system_audio"]))

    def _mic_state(self):
        """Under the microphone: that it's off, or heard only while a key is held."""
        s = self.settings
        on = bool(s["mic"])
        keys = hotkeys.split(s["hotkey_mute"])
        self.mic_row.set_recorded(on)
        self.mic_row.set_muted(on and bool(s["mic_muted"]))
        if on and s["mic_muted"]:
            self.mic_note.setText(tr("Microphone muted: its track is silent.") +
                                  (tr(" {show} unmutes it.", show=hotkeys.show(s['hotkey_mute'])) if keys else ""))
            self.mic_note.setProperty("role", "warn")
            self.mic_note_btn.setText(tr("Unmute"))
            self.mic_note_btn.setAccessibleName(tr("Unmute the microphone"))
        elif on and s["ptt"] and s["ptt_key"]:
            self.mic_note.setText(tr("Push to talk: heard while you hold {show}.", show=hotkeys.show(s['ptt_key'])))
            self.mic_note.setProperty("role", "dim")
            self.mic_note_btn.setText(tr("Change"))
            self.mic_note_btn.setAccessibleName(tr("Change push to talk in Settings"))
        else:
            self.mic_note_box.hide()
            return
        self.mic_note.style().unpolish(self.mic_note)
        self.mic_note.style().polish(self.mic_note)
        show_if(self.mic_note_box, True)

    def _mic_note_action(self):
        if self.settings["mic_muted"]:
            self.engine.toggle_mute()
        else:
            self.showSettings.emit("sound")

    # ---------------------------------------------------------------- the preview's size
    def _place_preview(self):
        """Beside the page (small), or across the top of it (big); back to exactly the small size."""
        pc = self.preview_card
        large = bool(self.settings["preview_large"])
        self.size_btn.setIcon(theme.icon("shrink" if large else "expand"))
        tip = tr("Make the preview smaller") if large else tr("Make the preview bigger")
        self.size_btn.setToolTip(tip)
        self.size_btn.setAccessibleName(tip)
        if large:
            self._right.removeWidget(pc)
            self._left.insertWidget(1, pc)
            pc.setMinimumWidth(0)
            pc.setMaximumWidth(16777215)
            self._fit_preview()
        else:
            self._left.removeWidget(pc)
            self._right.insertWidget(0, pc)
        self._fit_page(force=True)

    def _fit_page(self, force: bool = False):
        """The page to the window's width: the side column's width, beside the cards or under them, and the page
        centred on a very wide screen (see SIDE_MIN)."""
        if self._fitting or not hasattr(self, "latest_card"):
            return                              # (or still being made)
        self._fitting = True
        try:
            avail = self._scroll.viewport().width() - 2 * PAGE_MARGIN
            gap = self._root.spacing()
            left_min = self._left.minimumSize().width()
            left_easy = max(self._left.sizeHint().width(), 2 * max(c.sizeHint().width() for c in self._big_cards) + 16)
            stacked = avail < left_min + gap + SIDE_MIN
            side = SIDE_MIN if stacked else max(SIDE_MIN, min(SIDE_MAX, avail - gap - left_easy))
            extra = 0 if stacked else max(0, avail - gap - side - max(LEFT_MOST, left_easy))
            m = self._root.contentsMargins()
            margins = (PAGE_MARGIN + extra // 2, m.top(), PAGE_MARGIN + extra - extra // 2, m.bottom())
            if (m.left(), m.top(), m.right(), m.bottom()) != margins:
                self._root.setContentsMargins(*margins)
            if not force and stacked == self._stacked and side == getattr(self, "_side_w", None):
                return
            self._stacked, self._side_w = stacked, side
            root, right, lc, pc = self._root, self._right, self.latest_card, self.preview_card
            beside = pc is not None and not self.settings["preview_large"]          # the preview in the side column
            # beside: a column to the right, as tall as the page (Latest fills it); under: a row as wide as the cards
            root.setDirection(QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight)
            right.setDirection(QBoxLayout.Direction.LeftToRight if stacked else QBoxLayout.Direction.TopToBottom)
            root.setStretch(0, 0 if stacked else 1)
            root.setStretch(2, 1 if stacked else 0)
            right.setStretchFactor(lc, 1)
            if beside:
                pc.setFixedWidth(side)
                self.preview_view.setFixedHeight(round((side - 24) * 9 / 16))
            if stacked:
                lc.setMinimumWidth(0)
                lc.setMaximumWidth(16777215)
                shown = beside and pc.isVisibleTo(self)
                lc.setFixedHeight(pc.sizeHint().height() if shown else 240)
            else:
                lc.setFixedWidth(side)
                lc.setMinimumHeight(0)
                lc.setMaximumHeight(16777215)
        finally:
            self._fitting = False

    def _fit_preview(self):
        """Big: as wide as the page's column and as high as the picture's shape asks (16:9 until there's a picture;
        every screen side by side is lower), but never more than half the window."""
        pc = self.preview_card
        w = pc.width() - 24
        img = self.preview_view.p.image
        ratio = img.width() / img.height() if not img.isNull() and img.height() else 16 / 9
        h = max(SMALL_PREVIEW[1], min(int(w / ratio), int(self.height() * 0.5)))
        if self.preview_view.height() != h:
            self.preview_view.setFixedHeight(h)

    def _picture_shape(self):
        img = self.preview_view.p.image
        shape = (img.width(), img.height()) if not img.isNull() else None
        if shape != self._shape:
            self._shape = shape
            if self.settings["preview_large"]:
                self._fit_preview()

    def eventFilter(self, obj, e):
        if obj is self._scroll.viewport() and e.type() == QEvent.Type.Resize:
            self._fit_page()
        elif obj is self.sys_row.meter and e.type() == QEvent.Type.Resize:
            self.programs.set_meter_width(obj.width())
        elif obj is getattr(self, "preview_card", None) and e.type() == QEvent.Type.Resize and self.settings["preview_large"]:
            self._fit_preview()
        return super().eventFilter(obj, e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.preview_card is not None and self.settings["preview_large"]:
            self._fit_preview()

    def _pip_tip(self):
        self.pip_btn.setToolTip(theme.tip(tr("Picture in picture: the preview on top of every app, never recorded"),
                                          hotkeys.tip(self.settings, "hotkey_pip")))

    def set_pip(self, on: bool):
        if self.preview_card is not None:
            self.pip_btn.setChecked(on)

    def _source_kind(self, i: int):
        src = ("screen", "window", "screens", "card")[i]
        if i == 3 and not self.settings["card_device"]:
            self.fill_sources()                         # a card is chosen first; capture goes on as it is till then
            return
        if self._change({"source": src}):
            self.fill_sources()

    def _source_pick(self, i: int):
        data = self.source.itemData(i)
        if data is None:
            return
        if self.source_kind.current == 3:
            self._pick_card(data)
        elif self.source_kind.current == 2:
            self._set("layout", data)
        elif self.source_kind.current == 0:
            if data == "part":
                self._choose_part()
            elif data == "region":
                self._set("source", "region")
            else:
                self._change({"source": "screen", "monitor": int(data)})
        else:
            self._change({"window_exe": data[1], "window_title": data[0]})
        self.source.setToolTip(self.source.currentText())

    # ---------------------------------------------------------------- a part of the screen, a capture card
    def _choose_part(self):
        """Veils on every screen to drag the part out on; the list shows the choice as it was until it's taken."""
        from .region import RegionChooser
        if self._chooser is not None:
            return
        self._chooser = RegionChooser(self.settings["region"] if self.settings["source"] == "region" else None)

        def chosen(part):
            self._chooser = None
            if part and self._change({"region": part, "source": "region"}):
                return                                  # the list follows the setting
            self.fill_sources()
        self._chooser.chosen.connect(chosen)
        self._chooser.start()

    def _look_for_cards(self):
        import threading

        def work():
            found = sources.webcams()
            QTimer.singleShot(0, self, lambda: (setattr(self, "_cards", found),
                                                self.source_kind.current == 3 and self.fill_sources()))
        threading.Thread(target=work, daemon=True).start()

    def _pick_card(self, name: str):
        """A card chosen: its picture and sound are found first (about a second), then it's captured."""
        from . import card
        self.source.setEnabled(False)
        self.source.setToolTip(tr("Getting the capture card ready…"))

        def done(changes: dict, modes: list):
            self.source.setEnabled(True)
            changes["source"] = "card"
            if not self._change(changes):
                self.fill_sources()
        card.prepare(name, self, done)

    # ---------------------------------------------------------------- actions
    def _toggle_replay(self, on: bool):
        if on:
            self.engine.start_replay()
        else:
            self.engine.stop_replay()

    def _toggle_record(self):
        if self.engine.recording:
            self.engine.stop_recording()
        else:
            self.engine.start_recording()

    def _timer_menu(self):
        e = self.engine
        m = QMenu(self)
        lengths = [(15 * 60, tr("15 minutes")), (30 * 60, tr("30 minutes")), (3600, tr("1 hour")), (7200, tr("2 hours"))]
        acts = {}
        for secs, words in lengths:
            acts[m.addAction((tr("Stop in ") if e.recording else tr("Record for ")) + words)] = secs
        a_at = None
        if not e.recording:
            m.addSeparator()
            a_at = m.addAction(theme.icon("clock"), tr("Start at a time…"))
        a_off = None
        if e.timer_start_at or (e.recording and e.timer_stop_at):
            m.addSeparator()
            a_off = m.addAction(theme.icon("close"), tr("Cancel the timer"))
        m.aboutToShow.connect(lambda: theme.round_popup(m))
        got = m.exec(self.timer_btn.mapToGlobal(self.timer_btn.rect().bottomLeft()))
        if got in acts:
            e.record_for(acts[got])
        elif got is not None and got is a_at:
            d = StartAtDialog(self.window())
            if d.exec():
                e.record_at(d.when(), d.length())
        elif got is not None and got is a_off:
            e.cancel_timer()

    # ---------------------------------------------------------------- what's going on
    def update_state(self):
        e, s = self.engine, self.settings
        want = int(s["replay_seconds"])
        self.replay_switch.blockSignals(True)
        self.replay_switch.setChecked(e.replay_active or e.replay_starting)
        self.replay_switch.blockSignals(False)
        on = e.replay_active or e.replay_starting
        have = e.buffered_seconds() if on else 0.0             # starting again after a change: what it kept counts
        self.buffer.set_value(have, want, on and (e.replay_active or have > 0))
        if e.replay_starting:
            self.buffer_text.setText(tr("Starting again · {clock} kept", clock=clock(min(have, want))) if have > 0 else tr("Starting…"))
        elif e.replay_active:
            self.buffer_text.setText(tr("{clock} of {clock2} ready", clock=clock(min(have, want)), clock2=clock(want)) +
                                     (tr("  ·  memory full, so the oldest goes first") if e.mem_trimmed else ""))
        else:
            self.buffer_text.setText(tr("Off. Turn it on to save moments after they happen."))
        self.save_btn.setEnabled(on and have > 1)
        self._replay_icon.setPixmap(theme.icon("replay", "accent" if e.replay_active else "dim").pixmap(20, 20))
        rec = e.recording
        paused = rec and e.paused
        self.rec_btn.set_kind("stop" if rec else "record")
        self.rec_btn.setToolTip(theme.tip(tr("Stop recording") if rec else tr("Start recording"), hotkeys.tip(s, "hotkey_record")))
        self.sound_btn.setVisible(not rec)
        self.sound_btn.setEnabled(not e.stopping)
        self.sound_btn.setToolTip(theme.tip(tr("Record only the sound, in a sound file of its own"),
                                            hotkeys.tip(s, "hotkey_record_sound")))
        self.pause_btn.setEnabled(rec)
        on_timer = bool(e.timer_start_at or (rec and e.timer_stop_at))
        self.timer_btn.setIcon(theme.icon("stopwatch", "accent" if on_timer else "auto"))
        self.tools.set_text(self.timer_btn, tr("Timer on") if on_timer else tr("Timer"))
        self.tools.set_text(self.pause_btn, tr("Resume") if paused else tr("Pause"))
        self.pause_btn.setIcon(theme.icon("record" if paused else "pause"))
        self.pause_btn.setAccessibleName(tr("Resume recording") if paused else tr("Pause recording"))
        self.pause_btn.setToolTip(theme.tip(tr("Carry on recording") if paused else
                                            tr("Pause: the paused part is left out of the recording"),
                                            hotkeys.tip(s, "hotkey_pause")))
        if rec:
            t = e.recorded_seconds()
            self.rec_time.setText(clock(t))
            timer = e.timer_text()
            self.rec_info.setText(tr("Paused. Nothing is added until you resume.") if paused else
                                  tr("{recorded_size_text} so far. ", recorded_size_text=e.recorded_size_text()) + (f"{timer}." if timer else tr("Click to stop.")))
            self.rec_badge.set_role("warn" if paused else "bad")
            self.rec_badge.setText(tr("PAUSED") if paused else tr("REC"))
            self.rec_badge.show()
        else:
            self.rec_time.setText("0:00")
            timer = e.timer_text()
            self.rec_info.setText(e.busy_text or (f"{timer}." if timer else tr("Records until you stop it.")))
            self.rec_badge.hide()
        self.marker_btn.setEnabled(rec or e.replay_active)
        hk = s["hotkey_save"]
        if rec:
            stop = tr(" Press {show} to stop.", show=hotkeys.show(s['hotkey_record'])) if hotkeys.split(s["hotkey_record"]) else ""
            self.heading.setText(tr("Recording paused") if paused else tr("Recording sound") if e.rec_sound_only else tr("Recording"))
            self.subheading.setText((tr("The paused part is left out of the recording.") if paused else
                                     tr("The sound is being recorded, without the picture.") if e.rec_sound_only else
                                     tr("Everything is being recorded.")) + stop)
            self.badge.set_role("warn" if paused else "bad")
            self.badge.setText(tr("❚❚ PAUSED {clock}", clock=clock(e.recorded_seconds())) if paused else
                               tr("● REC {clock}", clock=clock(e.recorded_seconds())))
            self.badge.show()
        elif e.replay_active:
            self.heading.setText(tr("Instant replay is on"))
            self.subheading.setText(tr("Press {show} any time to save the last {length_text} as a clip.", show=hotkeys.show(hk), length_text=length_text(want))
                                    if hotkeys.split(hk) else tr("Save the last {length_text} as a clip any time.", length_text=length_text(want)))
            self.badge.set_role("accent")
            self.badge.setText(tr("● Replay on"))
            self.badge.show()
        else:
            self.heading.setText(tr("Ready to capture"))
            self.subheading.setText(tr("Turn on instant replay to save moments after they happen, or start a recording."))
            self.badge.hide()
        self.encoder_text.setText(e.encoder_summary())
        lost = e.frames_note()
        self.frames_badge.setVisible(bool(lost))
        self.frames_badge.setToolTip(lost + tr(". A lower frame rate or size, or a quicker setting in Settings › Video › "
                                     "Advanced encoding, helps.") if lost else "")
        self.tracks_text.setText(tracks_note(s))
        self.rec_btn.setEnabled(not e.stopping)
        if (rec or e.replay_active) and self.isVisible():
            self._slow.start()
        else:
            self._slow.stop()

    def _levels(self):
        lv = self.engine.levels()
        for key, row in self.fx_rows.items():
            if not row.isVisible():
                continue
            m = lv.get(key)
            if m is not None and (row.quiet or (key == "mic" and not self.engine._mic_gate())):
                m = None                                # muted for now: silence on its track, so none on its meter
            if m is None:
                if row.meter.active:
                    row.meter.clear()
                continue
            after = self.engine.filter_levels(key) if row.has_filters else None
            if after is not None:                       # as it comes out of its filters (a gate closed: nothing)
                row.meter.set_levels(after.peak, after.rms, after.clipped)
                continue
            row.meter.set_levels(m.peak, m.rms, m.clips[0] + m.clips[1] > 0)
        self.programs.show_levels()

    def _latest_menu(self, pos):
        it = self.latest.itemAt(pos)
        if it is not None:
            self.latestMenu.emit(it.data(Qt.ItemDataRole.UserRole), self.latest.viewport().mapToGlobal(pos))

    def fill_latest(self):
        self.latest.clear()
        hidden = self.hidden_paths()
        items = [c for c in self.library.latest(6 + len(hidden)) if c.path not in hidden][:6]             if self.library is not None else []
        for c in items:
            it = QListWidgetItem(c.icon(), f"{c.title}\n{c.when_text()} · {c.length_text()}")
            it.setData(Qt.ItemDataRole.UserRole, c.path)
            it.setToolTip(c.path)
            it.setSizeHint(QSize(260, 62))
            self.latest.addItem(it)
        self.latest.setVisible(bool(items))
        self.latest_empty.setVisible(not items)

    def showEvent(self, e):
        super().showEvent(e)
        self.engine.monitor(True)
        self._tick.start()
        self.update_state()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._tick.stop()
        self._slow.stop()
        self.engine.monitor(False)
