"""The start page: instant replay, recording, what's captured, and the sound going in."""
from __future__ import annotations

import math
import os

from PySide6.QtCore import QEvent, QFileInfo, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFileIconProvider, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QMenu, QScrollArea, QSlider, QVBoxLayout, QWidget)

from . import eg_theme as theme
from .chrome import BAND
from . import audio, hotkeys, look, replay_guard, sources
from .preview import PreviewView
from .widgets import (Badge, DurationSpin, LevelMeter, RoundAction, Segmented, ToggleSwitch, accent_button, button,
                      card)

REPLAY_LENGTHS = [(15, "15 seconds"), (30, "30 seconds"), (60, "1 minute"), (120, "2 minutes"), (300, "5 minutes"),
                  (600, "10 minutes"), (1200, "20 minutes")]
FPS = [30, 60, 120, 144, 240]
LAYOUTS = [("side", "Side by side"), ("stack", "One above the other"), ("pip", "Picture in picture"),
           ("follow", "The screen you're using")]


def fps_items(engine) -> list:
    """The frame rates, and the screen's own (Native, with the rate it is now)."""
    native = engine.native_fps() if engine is not None else 60
    return [(f, f"{f} fps") for f in FPS] + [(0, f"Native: {native} fps")]
KINDS = {"window": 1, "screens": 2, "card": 3}          # the source's place in What's captured (screen, region: 0)
RESOLUTIONS = [("native", "Native"), ("2160", "2160p"), ("1440", "1440p"), ("1080", "1080p"), ("720", "720p")]
QUALITY = [("standard", "Standard"), ("high", "High"), ("very_high", "Very high"), ("near_lossless", "Near lossless")]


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


def clock(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 3600:d}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:d}:{s % 60:02d}"


def length_text(seconds: int) -> str:
    """ "1 minute", "2 minutes 30 seconds", "1 hour 5 minutes"."""
    known = next((t for s, t in REPLAY_LENGTHS if s == seconds), None)
    if known:
        return known
    h, m, s = seconds // 3600, seconds // 60 % 60, seconds % 60

    def part(n, word):
        return f"{n} {word}{'' if n == 1 else 's'}" if n else ""
    return " ".join(x for x in (part(h, "hour"), part(m, "minute"), part(s, "second")) if x) or "0 seconds"


SMALL_PREVIEW = (300, 156)      # the preview card's width and the picture's height, beside the page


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


SLOT = 24                       # the room after a sound row's switch: a program's forget button, empty for the others


def _slot() -> QWidget:
    w = QWidget()
    w.setFixedWidth(SLOT)
    QHBoxLayout(w).setContentsMargins(0, 0, 0, 0)
    return w


class SoundRow(QWidget):
    """One sound going in: icon, name, device, meter, volume, on/off."""
    deviceChanged = Signal(str)
    volumeChanged = Signal(int)
    toggled = Signal(bool)

    def __init__(self, glyph: str, title: str, output: bool):
        super().__init__()
        self.output = output
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.icon = QLabel()
        self.icon.setFixedSize(20, 20)
        self.glyph = glyph
        self.title = theme.label(title, "Strong")
        self.title.setFixedWidth(92)
        self.device = QComboBox()
        self.device.setMinimumWidth(190)
        self.device.setMaximumWidth(320)
        self.device.setAccessibleName(f"{title} device")
        self.meter = LevelMeter(channels=2, compact=True)
        self.meter.setAccessibleName(f"{title} level")
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 200)
        self.volume.setValue(100)
        self.volume.setFixedWidth(90)
        self.volume.setAccessibleName(f"{title} volume")
        self.volume_text = QLabel("100%")
        self.volume_text.setFont(look.tabular("Caption"))
        self.volume_text.setProperty("role", "dim")
        self.volume_text.setFixedWidth(34)
        self.switch = ToggleSwitch(checked=True, name=f"Capture {title.lower()}")
        lay.addWidget(self.icon)
        lay.addWidget(self.title)
        lay.addWidget(self.device)
        lay.addWidget(self.meter, 1)
        lay.addWidget(self.volume)
        lay.addWidget(self.volume_text)
        lay.addWidget(self.switch)
        lay.addWidget(_slot())
        self.volume.valueChanged.connect(self._vol)
        self.switch.toggled.connect(self._on)
        self.device.activated.connect(lambda i: self.deviceChanged.emit(self.device.itemData(i) or ""))
        theme.notifier.changed.connect(self._paint_icon)
        self._paint_icon()

    muted = False                       # the microphone is on but off for now (Microphone off, push to talk)

    def _paint_icon(self):
        on = self.switch.isChecked() and not self.muted
        self.icon.setPixmap(theme.icon(self.glyph if on else ("mute" if self.output else "mic_off"), "dim" if on else "auto")
                            .pixmap(18, 18))

    def _vol(self, v: int):
        self.volume_text.setText(f"{v}%")
        self.volumeChanged.emit(v)

    def _on(self, on: bool):
        for w in (self.device, self.volume, self.volume_text):
            w.setEnabled(on)
        if not on:
            self.meter.clear()
        self._paint_icon()
        self.toggled.emit(on)

    def fill(self, devices, current: str):
        self.device.blockSignals(True)
        self.device.clear()
        d = next((x for x in devices if x.default), None)
        self.device.addItem(f"Default ({d.name})" if d else "Default", "")
        for x in devices:
            self.device.addItem(x.name, x.id)
        i = self.device.findData(current)
        self.device.setCurrentIndex(max(0, i))
        self.device.setToolTip(self.device.currentText())
        self.device.blockSignals(False)


class ProgramRow(QWidget):
    """A program under PC sound: its icon and name, how loud it is in recordings now, its volume there, on or off."""
    volumeChanged = Signal(str, int)        # program file, %
    toggled = Signal(str, bool)             # program file, on
    forget = Signal(str)
    NAME_W = 150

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
        self.meter.setAccessibleName(f"{name} level in recordings")
        self.meter.setToolTip(f"How loud {name} is in recordings, at the volume chosen")
        self.state = theme.label("", "Caption", "hint")
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 200)
        self.volume.setValue(100)
        self.volume.setFixedWidth(90)
        self.volume.setAccessibleName(f"{name} volume in recordings")
        self.volume.setToolTip(f"{name} in recordings and clips")
        self.volume_text = QLabel("100%")
        self.volume_text.setFont(look.tabular("Caption"))
        self.volume_text.setProperty("role", "dim")
        self.volume_text.setFixedWidth(34)
        self.switch = ToggleSwitch(checked=True, name=f"{name} in recordings")
        self.switch.setToolTip(f"Off: {name} is left out of recordings and clips")
        self.forget_btn = theme.icon_button("close", f"Forget {name}: back to 100 %, on", 14)
        self.forget_btn.setAccessibleName(f"Forget {name}")
        self.forget_btn.setFixedSize(SLOT, SLOT)          # the row's own height: it doesn't grow when the button shows
        slot = _slot()
        slot.layout().addWidget(self.forget_btn, 0, Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.icon)
        lay.addWidget(self.name)
        lay.addStretch(1)
        lay.addWidget(self.meter)
        lay.addWidget(self.state)
        self.set_meter_width(120)
        lay.addWidget(self.volume)
        lay.addWidget(self.volume_text)
        lay.addWidget(self.switch)
        lay.addWidget(slot)
        self.state.hide()
        self.volume.valueChanged.connect(self._vol)
        self.switch.toggled.connect(self._on)
        self.forget_btn.clicked.connect(lambda: self.forget.emit(self.exe))

    def _vol(self, v: int):
        self.volume_text.setText(f"{v}%")
        self.volumeChanged.emit(self.exe, v)

    def _on(self, on: bool):
        self._shown_on(on)
        self.toggled.emit(self.exe, on)

    def _shown_on(self, on: bool):
        for w in (self.volume, self.volume_text):
            w.setEnabled(on)
        if not on:
            self.meter.clear()

    def set_volume(self, v: int):
        if self.volume.isSliderDown() or self.volume.value() == v:
            return
        self.volume.blockSignals(True)
        self.volume.setValue(v)
        self.volume.blockSignals(False)
        self.volume_text.setText(f"{v}%")

    def set_on(self, on: bool):
        if self.switch.isChecked() == on:
            return
        self.switch.blockSignals(True)
        self.switch.setChecked(on)
        self.switch.blockSignals(False)
        self._shown_on(on)

    def set_meter_width(self, w: int):
        self.meter.setFixedWidth(w)
        self.state.setFixedWidth(w)

    def set_running(self, running: bool):
        """A program that isn't running: "Not running" where its meter is."""
        self.meter.setVisible(running)
        self.state.setVisible(not running)
        self.state.setText("" if running else "Not running")

    def show_level(self, m, gain: float):
        """m: its level (audio.Meter) or None; gain: its volume in recordings, 1.0 as it is."""
        if m is None or gain <= 0 or not self.switch.isChecked():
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
        head.addWidget(theme.label("Programs", "Caption", "dim"))
        head.addStretch(1)
        self.add_btn = button("Add a program", "link")
        self.add_btn.setToolTip("A program that plays sound but isn't in the list")
        self.add_btn.clicked.connect(self._add_menu)
        head.addWidget(self.add_btn)
        lay.addLayout(head)
        self.rows_lay = QVBoxLayout()
        self.rows_lay.setContentsMargins(0, 0, 0, 0)
        self.rows_lay.setSpacing(2)
        lay.addLayout(self.rows_lay)
        self.note = theme.label("", "Caption", "hint")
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
        settings.changed.connect(lambda k: k == "app_volumes" and self.refresh(look=False))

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
                row.setEnabled(self.can_mix)
                self.rows[k] = row
                self.rows_lay.addWidget(row)
            if k not in self._pending:
                row.set_volume(int(e.get("volume", 100)) if e else 100)
                row.set_on(e.get("on", True) is not False if e else True)
            row.set_running(k in self._running)
            row.forget_btn.setVisible(e is not None)
        if not self.can_mix:
            self.note.setText("The sound helper is too old to turn programs up or down. Run setup.ps1 again.")
        elif not self.rows:
            self.note.setText("Programs that play sound show up here, to turn up or down in recordings.")
        else:
            self.note.setText("Their volume in recordings and clips, or off; what you hear doesn't change. While one is "
                              "turned up, down or off, Windows' own sounds (notifications) are left out.")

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

    def _forget(self, exe: str):
        self._pending.pop(exe.lower(), None)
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
            act = m.addAction(f"{a.name}\tplaying now" if a.playing else a.name)
            act.triggered.connect(lambda _=False, a=a: self._add(a.exe, a.name, audio.exe_path(a.pid)))
        if not apps:
            none = m.addAction("Every program with sound is in the list")
            none.setEnabled(False)
        m.addSeparator()
        m.addAction("Choose a program file…").triggered.connect(self._add_file)
        m.aboutToShow.connect(lambda: theme.round_popup(m))
        m.exec(self.add_btn.mapToGlobal(self.add_btn.rect().bottomLeft()))

    def _add_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "The program to turn up or down in recordings",
                                              os.environ.get("ProgramFiles", ""), "Programs (*.exe)")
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
        return "Mixed into one track."
    extra = (["the game"] if s["game_track"] else []) + (["each program"] if s["program_tracks"] else [])
    if not extra:
        return "Each also goes on a track of its own."
    return "Each also goes on a track of its own, and so do " + (
        extra[0] if len(extra) == 1 else ", ".join(extra[:-1]) + " and " + extra[-1]) + "."


class CapturePage(QWidget):
    openClip = Signal(str)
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
        root = QHBoxLayout(body)
        root.setContentsMargins(28, 40 - BAND, 28, 24)
        root.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(16)
        root.addLayout(left, 1)

        # ---- heading
        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.heading = theme.label("Ready to capture", "Title")
        self.subheading = theme.label("", "Body", "dim")
        self.subheading.setWordWrap(True)
        titles.addWidget(self.heading)
        titles.addWidget(self.subheading)
        head.addLayout(titles, 1)
        self.badge = Badge("", "dim")
        head.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        left.addLayout(head)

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
        top.addWidget(theme.label("Instant replay", "Subtitle"))
        top.addStretch(1)
        self.replay_switch = ToggleSwitch(name="Instant replay")
        top.addWidget(self.replay_switch)
        rl.addLayout(top)
        line = QHBoxLayout()
        line.setSpacing(6)
        line.addWidget(theme.label("Keeps the last", "Body", "dim"))
        self.replay_len = QComboBox()
        for s, t in REPLAY_LENGTHS + [(-1, "Custom…")]:
            self.replay_len.addItem(t, s)
        self.replay_len.setAccessibleName("How much instant replay keeps")
        line.addWidget(self.replay_len)
        self.replay_custom = DurationSpin()
        self.replay_custom.setFixedWidth(92)
        self.replay_custom.setAccessibleName("Custom length, in minutes and seconds")
        self.replay_custom.setToolTip("Minutes and seconds (2:30), or hours (1:00:00)")
        self.replay_custom.hide()
        line.addWidget(self.replay_custom)
        line.addWidget(theme.label("ready to save.", "Body", "dim"))
        line.addStretch(1)
        rl.addLayout(line)
        self.buffer = BufferBar()
        rl.addWidget(self.buffer)
        self.buffer_text = theme.label("Off", "Caption", "hint")
        self.buffer_text.setFont(look.tabular("Caption"))
        rl.addWidget(self.buffer_text)
        rl.addStretch(1)
        act = QHBoxLayout()
        self.save_btn = accent_button("Save clip")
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
        top.addWidget(theme.label("Recording", "Subtitle"))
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
        self.rec_info = theme.label("Records until you stop it.", "Body", "dim")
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
        self.rec_hint = theme.label("Start or stop", "Caption", "hint")
        show_if(self.rec_hint, bool(hotkeys.split(settings["hotkey_record"])))
        act.addWidget(self.rec_hint)
        act.addWidget(self.rec_keys)
        act.addStretch(1)
        self.sound_btn = button("Sound only", "ghost", "wave")
        self.sound_btn.setAccessibleName("Record sound only")
        self.pause_btn = button("Pause", "ghost", "pause")
        self.pause_btn.setAccessibleName("Pause recording")
        self.marker_btn = button("Mark", "ghost", "flag")
        self.marker_btn.setToolTip(theme.tip("Mark a moment to find it later", hotkeys.tip(settings, "hotkey_marker")))
        self.shot_btn = button("Screenshot", "ghost", "camera")
        self.shot_btn.setToolTip(theme.tip("Save a picture of the screen", hotkeys.tip(settings, "hotkey_screenshot")))
        act.addWidget(self.sound_btn)
        act.addWidget(self.pause_btn)
        act.addWidget(self.marker_btn)
        act.addWidget(self.shot_btn)
        kl.addLayout(act)
        row.addWidget(kc, 1)

        # ---- what's captured
        sc, sl = card(spacing=12)
        top = QHBoxLayout()
        top.addWidget(theme.label("What's captured", "Strong"))
        top.addStretch(1)
        self.frames_badge = Badge("Frames lost", "warn")       # the encoder can't keep up (Engine._check_frames)
        self.frames_badge.hide()
        top.addWidget(self.frames_badge)
        self.encoder_text = theme.label("", "Caption", "hint")
        top.addWidget(self.encoder_text)
        sl.addLayout(top)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        self.source_kind = Segmented(["Screen", "Window", "Every screen", "Capture card"],
                                     icons=["monitor", "window", "screens", "game"])
        self.source_kind.setFixedWidth(480)
        self.source_kind.setAccessibleName("What to capture")
        self.source = QComboBox()
        self.source.setAccessibleName("Screen or window to capture")
        self.source.setMinimumWidth(260)
        self.refresh_btn = theme.icon_button("refresh", "Look for windows again")
        self.part_btn = theme.icon_button("crop", "Choose the part of the screen again")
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
        self.resolution = QComboBox()
        for key, text in RESOLUTIONS:
            self.resolution.addItem(text, key)
        self.resolution.setAccessibleName("Resolution")
        self.fps = QComboBox()
        self._fill_fps()
        self.fps.setAccessibleName("Frames per second")
        self.quality = QComboBox()
        for key, text in QUALITY:
            self.quality.addItem(f"{text} quality", key)
        self.quality.setAccessibleName("Quality")
        self.cursor_switch = ToggleSwitch(name="Show the pointer")
        vrow.addWidget(theme.label("Size", "Body", "dim"))
        vrow.addWidget(self.resolution)
        vrow.addSpacing(6)
        vrow.addWidget(self.fps)
        vrow.addSpacing(6)
        vrow.addWidget(self.quality)
        vrow.addStretch(1)
        vrow.addWidget(theme.label("Pointer", "Body", "dim"))
        vrow.addWidget(self.cursor_switch)
        sl.addLayout(vrow)
        # leave out overlays: while a game fills the screen, only the game's own window is recorded
        orow = QHBoxLayout()
        orow.setSpacing(8)
        otext = QVBoxLayout()
        otext.setSpacing(0)
        otext.addWidget(theme.label("Leave out overlays", "Body"))
        self.overlay_text = theme.label("", "Caption", "hint")
        self.overlay_text.setWordWrap(True)
        otext.addWidget(self.overlay_text)
        orow.addLayout(otext, 1)
        self.overlay_switch = ToggleSwitch(name="Leave out overlays")
        orow.addWidget(self.overlay_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        sl.addLayout(orow)
        # Hindsight's own windows: left out of captures unless this is on
        hrow = QHBoxLayout()
        hrow.setSpacing(8)
        htext = QVBoxLayout()
        htext.setSpacing(0)
        htext.addWidget(theme.label("Record Hindsight's windows", "Body"))
        self.self_text = theme.label("", "Caption", "hint")
        self.self_text.setWordWrap(True)
        htext.addWidget(self.self_text)
        hrow.addLayout(htext, 1)
        self.self_switch = ToggleSwitch(name="Record Hindsight's windows")
        hrow.addWidget(self.self_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        sl.addLayout(hrow)
        left.addWidget(sc)

        # ---- sound
        ac, al = card(spacing=12)
        top = QHBoxLayout()
        top.addWidget(theme.label("Sound", "Strong"))
        top.addStretch(1)
        self.tracks_text = theme.label("", "Caption", "hint")
        top.addWidget(self.tracks_text)
        al.addLayout(top)
        self.sys_row = SoundRow("volume", "PC sound", True)
        self.mic_row = SoundRow("mic", "Microphone", False)
        al.addWidget(self.sys_row)
        self.programs = ProgramsBox(settings)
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
        left.addWidget(ac)
        left.addStretch(1)

        # ---- latest clips
        right = QVBoxLayout()
        right.setSpacing(16)
        root.addLayout(right)
        # ---- the preview
        self.preview_card = None
        if preview is not None:
            pc, pl = card(margins=(12, 12, 12, 12), spacing=8)
            pc.setFixedWidth(SMALL_PREVIEW[0])
            top = QHBoxLayout()
            top.addWidget(theme.label("Preview", "Strong"))
            top.addStretch(1)
            self.size_btn = theme.icon_button("expand", "", 16)
            self.size_btn.clicked.connect(lambda: self._set("preview_large", not self.settings["preview_large"]))
            top.addWidget(self.size_btn)
            self.pip_btn = theme.icon_button("pip", "", 16, checkable=True)
            self.pip_btn.setAccessibleName("Picture in picture")
            self.pip_btn.clicked.connect(lambda: self.pipRequested.emit())
            top.addWidget(self.pip_btn)
            pl.addLayout(top)
            self.preview_view = PreviewView(preview, radius=6)
            self.preview_view.setFixedHeight(SMALL_PREVIEW[1])
            self.preview_view.setToolTip("What's being captured. Hindsight's own windows are left out.")
            pl.addWidget(self.preview_view)
            right.addWidget(pc)
            self.preview_card = pc
            self._left, self._right = left, right
            pc.installEventFilter(self)
            self._shape = None
            preview.frame.connect(self._picture_shape)
            pc.setVisible(bool(settings["preview"]))
            self._pip_tip()
            self._place_preview()
        lc, ll = card(margins=(12, 14, 12, 12), spacing=8)
        lc.setFixedWidth(300)
        top = QHBoxLayout()
        top.addWidget(theme.label("Latest", "Strong"))
        top.addStretch(1)
        self.all_btn = button("See all", "link")
        top.addWidget(self.all_btn)
        ll.addLayout(top)
        self.latest = QListWidget()
        self.latest.setObjectName("clipList")
        self.latest.setIconSize(QSize(96, 54))
        self.latest.setFrameShape(QFrame.Shape.NoFrame)
        self.latest.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.latest.setSpacing(2)
        ll.addWidget(self.latest, 1)
        self.latest_empty = theme.label("Clips and recordings you save show up here.", "Body", "hint")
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
        self.sys_row.toggled.connect(lambda on: self._set("system_audio", on))
        self.sys_row.toggled.connect(self.programs.setEnabled)
        self.mic_row.toggled.connect(lambda on: self._set("mic", on))
        self.sys_row.volumeChanged.connect(lambda v: self.settings.set("system_volume", v))
        self.mic_row.volumeChanged.connect(lambda v: self.settings.set("mic_volume", v))
        self.sys_row.deviceChanged.connect(lambda d: self._set("system_device", d))
        self.mic_row.deviceChanged.connect(lambda d: self._set("mic_device", d))
        self.all_btn.clicked.connect(self.showClips.emit)
        self.latest.itemActivated.connect(lambda it: self.openClip.emit(it.data(Qt.ItemDataRole.UserRole)))
        self.latest.itemClicked.connect(lambda it: self.openClip.emit(it.data(Qt.ItemDataRole.UserRole)))
        engine.stateChanged.connect(self.update_state)
        settings.changed.connect(self._setting_changed)
        if library is not None:
            library.changed.connect(self.fill_latest)
        self._tick = QTimer(self, interval=33, timeout=self._levels)
        self._slow = QTimer(self, interval=500, timeout=self.update_state)
        self.update_state()
        self.fill_latest()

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
        self.sys_row.switch.setChecked(bool(s["system_audio"]))
        self.programs.setEnabled(bool(s["system_audio"]))
        self.mic_row.switch.setChecked(bool(s["mic"]))
        self.sys_row.volume.setValue(int(s["system_volume"]))
        self.mic_row.volume.setValue(int(s["mic_volume"]))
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

    def _setting_changed(self, key):
        if key in ("hotkey_save", "hotkey_record", "hotkey_marker", "hotkey_screenshot"):
            set_keycap(self.save_keys, self.settings["hotkey_save"])
            set_keycap(self.rec_keys, self.settings["hotkey_record"])
            show_if(self.rec_hint, bool(hotkeys.split(self.settings["hotkey_record"])))
            self.marker_btn.setToolTip(theme.tip("Mark a moment to find it later", hotkeys.tip(self.settings, "hotkey_marker")))
            self.shot_btn.setToolTip(theme.tip("Save a picture of the screen", hotkeys.tip(self.settings, "hotkey_screenshot")))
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
        elif key == "system_audio":
            self.sys_row.switch.setChecked(bool(self.settings["system_audio"]))
        elif key == "mic":
            self.mic_row.switch.setChecked(bool(self.settings["mic"]))
        elif key in ("system_device", "mic_device"):
            self.fill_devices()

    def fill_sources(self, look_again: bool = False):
        self.source.clear()
        self.part_btn.setVisible(self.source_kind.current == 0 and self.settings["source"] == "region")
        if self.source_kind.current == 3:               # a capture card
            self.refresh_btn.show()
            self.refresh_btn.setToolTip("Look for capture cards again")
            self.source.setAccessibleName("Capture card")
            if self._cards is None or look_again:
                self._look_for_cards()
            cur = self.settings["card_device"] or ""
            names = list(self._cards or [])
            if cur and cur not in names:
                names.append(cur)
            if not names:
                self.source.addItem("Looking for capture cards…" if self._cards is None else
                                    "No capture card was found", None)
            else:
                self.source.addItem("Choose the capture card", None)
            for n in names:
                gone = self._cards is not None and n not in self._cards
                self.source.addItem(theme.icon("game"), n + (" (not found)" if gone else ""), n)
            self.source.setCurrentIndex(max(0, self.source.findData(cur)) if cur else 0)
            self.source.setToolTip("Its picture and sound: Settings › Capture card")
            return
        self.refresh_btn.setToolTip("Look for windows again")
        if self.source_kind.current == 2:               # every screen: how they're put together
            self.refresh_btn.hide()
            n = len(sources.monitors())
            for key, text in LAYOUTS:
                self.source.addItem(theme.icon("screens"), text, key)
            self.source.setCurrentIndex(max(0, self.source.findData(self.settings["layout"])))
            self.source.setAccessibleName("How the screens are put together")
            self.source.setToolTip("Only one screen is connected now: it's recorded on its own." if n < 2 else
                                   "More in Settings › Every screen")
            return
        self.source.setAccessibleName("Screen or window to capture")
        if self.source_kind.current == 0:
            self.refresh_btn.hide()
            mons = sources.monitors()
            for i, m in enumerate(mons):
                self.source.addItem(theme.icon("monitor"), m.label, i)
            r = self.engine.region(mons) if self.settings["source"] == "region" else None
            if r is not None:
                name = r[0].friendly or f"screen {mons.index(r[0]) + 1}"
                self.source.addItem(theme.icon("crop"), f"A part of {name}: {r[3]} × {r[4]}", "region")
            self.source.addItem(theme.icon("crop"), "A part of a screen…" if r is None else "Another part…", "part")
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
                self.source.addItem("No windows to capture", None)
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
        self.mic_row.fill(audio.devices(False), self.settings["mic_device"])

    def _self_state(self):
        self.self_text.setText(
            "Off: Hindsight and its preview are left out of recordings, clips and screenshots." if
            self.settings["hide_from_capture"] else
            "Hindsight is recorded like any other window, and can be chosen as the window to capture. The preview "
            "shows itself in itself.")

    def _overlay_state(self):
        src = self.settings["source"]
        self.overlay_switch.setEnabled(src == "screen")
        self.overlay_text.setText(
            "A window's capture already leaves them out." if src == "window" else
            "Every screen is recorded whole, with what's on top of it." if src == "screens" else
            "The part of the screen is recorded with what's on top of it." if src == "region" else
            "A capture card has no overlays of this PC's." if src == "card" else
            "While a game fills the screen, only the game's own window is recorded, not overlay windows or "
            "notifications on top of it.")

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

    def _mic_state(self):
        """Under the microphone: that it's off, or heard only while a key is held."""
        s = self.settings
        on = bool(s["mic"])
        keys = hotkeys.split(s["hotkey_mute"])
        self.mic_row.muted = on and bool(s["mic_muted"])
        self.mic_row._paint_icon()
        if on and s["mic_muted"]:
            self.mic_note.setText("Microphone off: its track is silent." +
                                  (f" {hotkeys.show(s['hotkey_mute'])} turns it back on." if keys else ""))
            self.mic_note.setProperty("role", "warn")
            self.mic_note_btn.setText("Turn on")
            self.mic_note_btn.setAccessibleName("Turn the microphone back on")
        elif on and s["ptt"] and s["ptt_key"]:
            self.mic_note.setText(f"Push to talk: heard while you hold {hotkeys.show(s['ptt_key'])}.")
            self.mic_note.setProperty("role", "dim")
            self.mic_note_btn.setText("Change")
            self.mic_note_btn.setAccessibleName("Change push to talk in Settings")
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
        tip = "Make the preview smaller" if large else "Make the preview bigger"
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
            pc.setFixedWidth(SMALL_PREVIEW[0])
            self.preview_view.setFixedHeight(SMALL_PREVIEW[1])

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
        if obj is self.sys_row.meter and e.type() == QEvent.Type.Resize:
            self.programs.set_meter_width(obj.width())
        elif obj is getattr(self, "preview_card", None) and e.type() == QEvent.Type.Resize and self.settings["preview_large"]:
            self._fit_preview()
        return super().eventFilter(obj, e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.preview_card is not None and self.settings["preview_large"]:
            self._fit_preview()

    def _pip_tip(self):
        self.pip_btn.setToolTip(theme.tip("Picture in picture: the preview on top of every app, never recorded",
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
        self.source.setToolTip("Getting the capture card ready…")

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
            self.buffer_text.setText(f"Starting again · {clock(min(have, want))} kept" if have > 0 else "Starting…")
        elif e.replay_active:
            self.buffer_text.setText(f"{clock(min(have, want))} of {clock(want)} ready" +
                                     ("  ·  memory full, so the oldest goes first" if e.mem_trimmed else ""))
        else:
            self.buffer_text.setText("Off. Turn it on to save moments after they happen.")
        self.save_btn.setEnabled(on and have > 1)
        self._replay_icon.setPixmap(theme.icon("replay", "accent" if e.replay_active else "dim").pixmap(20, 20))
        rec = e.recording
        paused = rec and e.paused
        self.rec_btn.set_kind("stop" if rec else "record")
        self.rec_btn.setToolTip(theme.tip("Stop recording" if rec else "Start recording", hotkeys.tip(s, "hotkey_record")))
        self.sound_btn.setVisible(not rec)
        self.sound_btn.setEnabled(not e.stopping)
        self.sound_btn.setToolTip(theme.tip("Record only the sound, in a sound file of its own",
                                            hotkeys.tip(s, "hotkey_record_sound")))
        self.pause_btn.setEnabled(rec)
        self.pause_btn.setText("Resume" if paused else "Pause")
        self.pause_btn.setIcon(theme.icon("record" if paused else "pause"))
        self.pause_btn.setAccessibleName("Resume recording" if paused else "Pause recording")
        self.pause_btn.setToolTip(theme.tip("Carry on recording" if paused else
                                            "Pause: the paused part is left out of the recording",
                                            hotkeys.tip(s, "hotkey_pause")))
        if rec:
            t = e.recorded_seconds()
            self.rec_time.setText(clock(t))
            self.rec_info.setText("Paused. Nothing is added until you resume." if paused else
                                  f"{e.recorded_size_text()} so far. Click to stop.")
            self.rec_badge.set_role("warn" if paused else "bad")
            self.rec_badge.setText("PAUSED" if paused else "REC")
            self.rec_badge.show()
        else:
            self.rec_time.setText("0:00")
            self.rec_info.setText("Records until you stop it." if not e.busy_text else e.busy_text)
            self.rec_badge.hide()
        self.marker_btn.setEnabled(rec or e.replay_active)
        hk = s["hotkey_save"]
        if rec:
            stop = f" Press {hotkeys.show(s['hotkey_record'])} to stop." if hotkeys.split(s["hotkey_record"]) else ""
            self.heading.setText("Recording paused" if paused else "Recording sound" if e.rec_sound_only else "Recording")
            self.subheading.setText(("The paused part is left out of the recording." if paused else
                                     "The sound is being recorded, without the picture." if e.rec_sound_only else
                                     "Everything is being recorded.") + stop)
            self.badge.set_role("warn" if paused else "bad")
            self.badge.setText(f"❚❚ PAUSED {clock(e.recorded_seconds())}" if paused else
                               f"● REC {clock(e.recorded_seconds())}")
            self.badge.show()
        elif e.replay_active:
            self.heading.setText("Instant replay is on")
            self.subheading.setText(f"Press {hotkeys.show(hk)} any time to save the last {length_text(want)} as a clip."
                                    if hotkeys.split(hk) else f"Save the last {length_text(want)} as a clip any time.")
            self.badge.set_role("accent")
            self.badge.setText("● Replay on")
            self.badge.show()
        else:
            self.heading.setText("Ready to capture")
            self.subheading.setText("Turn on instant replay to save moments after they happen, or start a recording.")
            self.badge.hide()
        self.encoder_text.setText(e.encoder_summary())
        lost = e.frames_note()
        self.frames_badge.setVisible(bool(lost))
        self.frames_badge.setToolTip(lost + ". A lower frame rate or size, or a quicker setting in Settings › Video › "
                                     "Advanced encoding, helps." if lost else "")
        self.tracks_text.setText(tracks_note(s))
        self.rec_btn.setEnabled(not e.stopping)
        if (rec or e.replay_active) and self.isVisible():
            self._slow.start()
        else:
            self._slow.stop()

    def _levels(self):
        lv = self.engine.levels()
        for row, key in ((self.sys_row, "system"), (self.mic_row, "mic")):
            m = lv.get(key)
            if key == "mic" and m is not None and not self.engine._mic_gate():
                m = None                                # off for now: silence on its track, so none on its meter
            if m is None:
                if row.meter.active:
                    row.meter.clear()
                continue
            row.meter.set_levels(m.peak, m.rms, m.clips[0] + m.clips[1] > 0)
        self.programs.show_levels()

    def fill_latest(self):
        self.latest.clear()
        items = self.library.latest(6) if self.library is not None else []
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
