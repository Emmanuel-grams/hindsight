"""Settings: every choice in one place, in sections (video, sound, instant replay, keys, files, startup, appearance), each
a card of rows: what it is and what it does on the left, the control on the right. Changes apply at once; there is no
Save button. A list of the sections on the left jumps to them and follows the scrolling."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import winreg
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QAbstractButton, QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QMenu, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from . import audio, camera, encoders, hotkeys, paths, personkey, replay_guard, sources
from .engine import custom_size
from . import eg_theme as theme
from .camplace import CamPlace
from .capture_page import LAYOUTS, QUALITY, REPLAY_LENGTHS, RESOLUTIONS, fps_items
from .chrome import BAND
from .widgets import Combo, DurationSpin, KeyField, PadField, PageWidth, Segmented, ToggleSwitch, button, hline
from . import i18n
from .i18n import tr, trn

SECTIONS = [("video", tr("Video"), "video"), ("screens", tr("Every screen"), "screens"), ("camera", tr("Camera"), "webcam"),
            ("card", tr("Capture card"), "game"), ("sound", tr("Sound"), "volume"), ("replay", tr("Instant replay"), "replay"), ("keys", tr("Keys"), "keyboard"),
            ("files", tr("Files"), "folder"), ("startup", tr("Startup and messages"), "home"), ("appearance", tr("Appearance"), "palette"),
            ("about", tr("About"), "info")]
CORNERS = [("tl", tr("Top left")), ("tr", tr("Top right")), ("bl", tr("Bottom left")), ("br", tr("Bottom right"))]
CAM_PLACES = CORNERS + [("free", tr("Where you put it"))]
CAM_SHAPES = [("as_is", tr("As the camera sees it")), ("rounded", tr("Rounded corners")), ("square", tr("Square")), ("round", tr("Round"))]
CAM_BORDERS = [(0, tr("None")), (2, tr("Thin")), (4, tr("Medium")), (8, tr("Thick"))]
CAM_ZOOMS = [(100, tr("Whole picture")), (125, "125 %"), (150, "150 %"), (200, "200 %")]
CAM_KEYS = [("off", tr("Kept")), ("green", tr("Green screen")), ("wall", tr("A plain wall")), ("person", tr("Anything behind you"))]
STORAGE = [(0, tr("No limit")), (25, tr("25 GB")), (50, tr("50 GB")), (100, tr("100 GB")), (250, tr("250 GB")), (500, tr("500 GB")),
           (1000, tr("1 TB"))]
AGES = [(0, tr("As long as there's room")), (7, tr("A week")), (30, tr("A month")), (90, tr("Three months")), (365, tr("A year"))]
KEY_GROUPS = [(hotkeys.EVERYWHERE, tr("Everywhere, also in games")), (hotkeys.WINDOW, tr("Between pages")),
              (hotkeys.CLIPS, tr("On the Clips page")), (hotkeys.EDITOR, tr("In the clip editor"))]
CODECS = [("h264", tr("H.264: plays everywhere")), ("hevc", tr("HEVC: smaller files, newer devices")),
          ("av1", tr("AV1: smallest files, newest devices"))]
# under the choice: what each gives and costs (sizes measured on game footage with NVENC, at the same quality setting)
CODEC_NOTES = {
    "hevc": tr("Nearly the same picture as H.264 in files about 45 % smaller. Saves for sharing are still H.264; a "
               "clip copied straight into a chat needs a player that has HEVC."),
    "av1": tr("The same picture as H.264 in files about 40 % smaller. Saves for sharing are still H.264, which plays "
              "everywhere; a clip copied straight into a chat needs a player that has AV1 (Discord on a PC and web "
              "browsers do, iPhones before the 15 Pro don't). Instant replay keeps it on the drive, not in memory, and "
              "saving a clip takes a second or two longer."),
}
BITRATES = [(128, tr("128 kbps")), (160, tr("160 kbps")), (192, tr("192 kbps (recommended)")), (256, tr("256 kbps")), (320, tr("320 kbps"))]
MIC_SIDES = [("auto", tr("Automatic: the side that has sound")), ("left", "Left"), ("right", "Right"), ("both", tr("Both, mixed"))]
SLOTS = [(6, tr("Six at once")), (8, tr("Eight at once")), (12, tr("Twelve at once"))]
RATES = [("quality", tr("Quality")), ("vbr", tr("Bitrate")), ("cbr", tr("Steady bitrate"))]
MBPS = [(m, tr("{m} Mbps", m=m)) for m in (4, 6, 8, 10, 15, 20, 30, 40, 50, 80, 100)]
KEYS = [(0.5, tr("Twice a second")), (1.0, tr("Every second (recommended)")), (2.0, tr("Every 2 seconds"))]
SPEED_ITEMS = [("auto", tr("Automatic (recommended)"))] + [(n, f"{n}: {w}") for n, w in
                                                       ((1, "fastest"), (2, "faster"), (3, "fast"), (4, "balanced"),
                                                        (5, "better"), (6, tr("better still")), (7, tr("best quality")))]
BFRAMES = [("auto", tr("Automatic")), (0, tr("Off")), (1, "1"), (2, "2"), (3, "3"), (4, "4")]
VOLUMES = [(25, "25 %"), (50, "50 %"), (75, "75 %"), (100, "100 %")]
MEMORY = [(1, tr("Up to 1 GB")), (2, tr("Up to 2 GB")), (3, tr("Up to 3 GB")), (4, tr("Up to 4 GB"))]
AFTER = [(0, tr("Off")), (5, tr("5 seconds")), (10, tr("10 seconds")), (15, tr("15 seconds")), (30, tr("30 seconds"))]
FPS_CORNERS = [("top_left", tr("Top left")), ("top_right", tr("Top right")), ("bottom_left", tr("Bottom left")),
               ("bottom_right", tr("Bottom right"))]
HIDE_CLIP = [("capture", tr("Stop it, back to Capture")), ("clips", tr("Stop it, back to the clips")),
             ("stay", tr("Leave it open and playing"))]
AUTO_SOURCE = [("either", tr("The microphone or PC sound")), ("mic", tr("The microphone")), ("pc", tr("PC sound"))]
AUTO_SENS = [("low", tr("Only very loud")), ("medium", tr("Clearly louder than usual")), ("high", tr("A bit louder than usual"))]
AUTO_LEN = [(15, tr("15 seconds")), (30, tr("30 seconds")), (45, tr("45 seconds")), (60, tr("1 minute")), (90, tr("1.5 minutes"))]
PLAY = [("off", tr("Off: as set above")), ("replay", tr("Instant replay while a game runs")), ("record", tr("Record each game"))]
SPLIT = [("off", tr("One file")), ("30m", tr("A file every 30 minutes")), ("60m", tr("A file every hour")),
         ("4gb", tr("A file every 4 GB"))]


class MsSpin(QSpinBox):
    """A shift in time in milliseconds, -1000 to +1000 (+ later), shown with its sign."""

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.setRange(-1000, 1000)
        self.setSingleStep(10)
        self.setSuffix(" ms")
        self.setAccelerated(True)
        self.setKeyboardTracking(False)              # typed: taken on Enter or when it loses the focus
        self.setFixedWidth(112)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setAccessibleName(name)

    def textFromValue(self, v: int) -> str:
        return f"{int(v):+d}" if v else "0"
# words people search for that a section's own text doesn't say
SEARCH_WORDS = {"video": "fps frames resolution bitrate codec encoder nvenc amf quick sync h264 hevc av1 mp4 mkv quality advanced keyframe key frame gop cbr vbr preset b-frames lookahead look-ahead dropped tutorial clicks mouse keystrokes keyboard typing overlay lossless exact custom size width height scale",
                "screens": "monitors displays multiple dual two screens picture in picture",
                "camera": "webcam facecam face cam sync delay timing mirror flip zoom crop round circle border green screen chroma key background wall position move drag",
                "card": "console playstation ps5 xbox switch hdmi elgato cam link capture device external",
                "sound": "audio volume mixer microphone mic speakers headset tracks programs apps discord spotify game monitor hear sync delay offset latency timing flac lossless second guest",
                "replay": "buffer clip length minutes seconds drive disk restart start over ask per game profile profiles each game", "keys": "hotkeys shortcuts keybinds bindings "
                "bind rebind controller gamepad xbox", "files": "folder storage disk drive space location save path",
                "startup": "start windows tray notifications chime boot", "appearance": "theme dark light colour color accent",
                "about": "version update install automatic download log crash problem report bug github"}
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = paths.APP_NAME
from .updates import VERSION  # noqa: E402 (one version for About, the update check and the installer)


# ---------------------------------------------------------------- start with Windows

def autostart_command() -> str:
    """What Windows runs at sign-in: the packaged program, or this Python with the app's module."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --startup'
    exe = sys.executable
    w = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return f'"{w if os.path.exists(w) else exe}" -m egrec --startup'


def set_autostart(on: bool) -> bool:
    """Start with Windows on or off: the Run entry, and Windows' own on/off beside it (Task Manager's Startup apps and
    Settings › Apps › Startup), written on too, so one switched off there is on again."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, autostart_command())
            else:
                try:
                    winreg.DeleteValue(k, APP_NAME)
                except FileNotFoundError:
                    pass
    except OSError:
        return False
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, paths.APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_BINARY, APPROVED_ON)
            else:
                try:
                    winreg.DeleteValue(k, APP_NAME)
                except FileNotFoundError:
                    pass
    except OSError:
        pass                                            # (only Windows' list; the Run entry is what starts it)
    return True


APPROVED_ON = bytes([2] + [0] * 11)                     # Windows' "on" (03 is switched off in Task Manager)


def autostart_on() -> bool:
    """Hindsight starts with Windows: its Run entry is there and it isn't switched off in Task Manager."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
    except OSError:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, paths.APPROVED_KEY) as k:
            data, _ = winreg.QueryValueEx(k, APP_NAME)
    except OSError:
        return True                                     # nothing written there yet: on
    return not (isinstance(data, bytes) and data and data[0] & 1)


# ---------------------------------------------------------------- parts

class Row(QWidget):
    """One setting: name and a line about it on the left, its control on the right."""

    def __init__(self, title: str, text: str = "", control: QWidget | None = None, glyph: str = ""):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(12)
        if glyph:
            ic = QLabel()
            ic.setFixedSize(20, 20)
            ic.setPixmap(theme.icon(glyph, "dim").pixmap(18, 18))
            lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = theme.label(title, "Body")
        col.addWidget(self.title)
        self.text = theme.label(text, "Caption", "dim")
        self.text.setWordWrap(True)
        if not text:
            self.text.hide()        # (not setVisible(True): with no parent yet that makes it a window of its own for a
                                    # moment, ~20 ms each; 94 rows made Hindsight take 9 s to start)
        col.addWidget(self.text)
        self.error = theme.label("", "Caption")
        self.error.setProperty("role", "bad")
        self.error.setWordWrap(True)
        self.error.hide()
        col.addWidget(self.error)
        lay.addLayout(col, 1)
        self._col = col
        self.controls = QHBoxLayout()
        self.controls.setSpacing(8)
        lay.addLayout(self.controls)
        if control is not None:
            self.add(control)
        self.setMinimumHeight(60)

    def add(self, w: QWidget):
        self.controls.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter)
        if not w.accessibleName():
            w.setAccessibleName(self.title.text())
        return w

    def set_text(self, text: str):
        self.text.setText(text)
        self.text.setVisible(bool(text))

    def nest(self):
        """A choice that belongs to the setting above it (shown while that's on): set in, its icon under that one's
        name."""
        m = self.layout().contentsMargins()
        self.layout().setContentsMargins(m.left() + 32, m.top(), m.right(), m.bottom())
        self.nested = True
        return self

    def align_top(self):
        """For a tall control: the name and its words at the top, not spread down the row."""
        self._col.addStretch(1)

    def set_error(self, text: str, role: str = "bad"):
        """A problem with this setting ("bad"), or something to know about it ("warn")."""
        if self.error.property("role") != role:
            self.error.setProperty("role", role)
            self.error.style().unpolish(self.error)
            self.error.style().polish(self.error)
        self.error.setText(text)
        self.error.setVisible(bool(text))


class Group(QFrame):
    """A section's card: rows with hairlines between them."""

    def __init__(self):
        super().__init__()
        self.setObjectName("card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 4, 0, 4)
        self.lay.setSpacing(0)
        self.rows: list[QWidget] = []
        self.lines: list[QWidget | None] = []     # the hairline above each row (none above the first)
        self.extra: dict[QWidget, QWidget] = {}    # something shown under a row, with it (the apps with tracks)

    def add(self, row: QWidget) -> QWidget:
        wrap = None
        if self.rows:
            line = hline()
            line.setContentsMargins(16, 0, 16, 0)
            wrap = QWidget()
            wl = QHBoxLayout(wrap)
            wl.setContentsMargins(48 if getattr(row, "nested", False) else 16, 0, 16, 0)   # set in with its row
            wl.addWidget(line)
            self.lay.addWidget(wrap)
        self.lay.addWidget(row)
        self.rows.append(row)
        self.lines.append(wrap)
        return row

    def rows_after(self, row: QWidget) -> list[QWidget]:
        return self.rows[self.rows.index(row) + 1:]

    def set_visible(self, row: QWidget, on: bool):
        """A row shown or hidden with the hairline above it."""
        i = self.rows.index(row)
        row.setVisible(on)
        if self.lines[i] is not None:
            self.lines[i].setVisible(on)

    def show_rows(self, shown: set) -> bool:
        """Only these rows (a search), with hairlines only between them. Whether any is left."""
        first = True
        for row, line in zip(self.rows, self.lines):
            on = row in shown
            row.setVisible(on)
            if line is not None:
                line.setVisible(on and not first)
            if row in self.extra:
                self.extra[row].setVisible(on)
            first = first and not on
        return not first


class Swatch(QAbstractButton):
    """A round accent colour to choose; the chosen one has a ring."""

    def __init__(self, key: str, name: str, colour: str):
        super().__init__()
        self.key, self.colour = key, QColor(colour)
        self.setCheckable(True)
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(name)
        self.setAccessibleName(tr("{name} accent", name=name))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._hover = False

    def enterEvent(self, e):
        self._hover = True
        self.update()

    def leaveEvent(self, e):
        self._hover = False
        self.update()

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        if self.isChecked() or self.hasFocus():
            p.setPen(QPen(k.text if self.isChecked() else k.text2, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(r)
        inner = r.adjusted(4, 4, -4, -4) if (self.isChecked() or self.hasFocus()) else r.adjusted(2, 2, -2, -2)
        c = self.colour if k.dark else self.colour.darker(108)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c.lighter(110) if self._hover else c)
        p.drawEllipse(inner)


class SectionList(QWidget):
    """The sections, to jump to; the one in view is marked with the accent pill (as the rail)."""
    chosen = Signal(int)

    ROW = 36

    def __init__(self):
        super().__init__()
        self.setFixedWidth(200)
        self.current = 0
        self.hover = -1
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(tr("Settings sections"))
        self._y = 0.0
        self._t = QTimer(self, interval=16, timeout=self._step)
        self._target = 0.0
        self.setMinimumHeight(len(SECTIONS) * self.ROW)
        self.found: set[int] | None = None        # a search: the sections with something that matches
        theme.notifier.changed.connect(self.update)

    def set_found(self, found: set[int] | None):
        self.found = found
        self.update()

    def _usable(self, i: int) -> bool:
        return self.found is None or i in self.found

    def set_current(self, i: int, animate: bool = True):
        if i == self.current:
            return
        self.current = i
        self._target = float(i)
        if animate and theme.animations_allowed():
            self._t.start()
        else:
            self._y = self._target
            self.update()

    def _step(self):
        d = self._target - self._y
        if abs(d) < 0.01:
            self._y = self._target
            self._t.stop()
        else:
            self._y += d * 0.3
        self.update()

    def _at(self, y: float) -> int:
        i = int(y // self.ROW)
        return i if 0 <= i < len(SECTIONS) else -1

    def mouseMoveEvent(self, e):
        i = self._at(e.position().y())
        if i != self.hover:
            self.hover = i
            self.setCursor(Qt.CursorShape.PointingHandCursor if i >= 0 else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, e):
        self.hover = -1
        self.update()

    def mousePressEvent(self, e):
        i = self._at(e.position().y())
        if i >= 0 and self._usable(i):
            self.set_current(i)
            self.chosen.emit(i)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            step = 1 if e.key() == Qt.Key.Key_Down else -1
            i = self.current + step
            while 0 <= i < len(SECTIONS) and not self._usable(i):
                i += step
            if 0 <= i < len(SECTIONS):
                self.set_current(i)
                self.chosen.emit(i)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        f = theme.font("Body")
        p.setFont(f)
        for i, (_, name, glyph) in enumerate(SECTIONS):
            r = QRectF(0, i * self.ROW + 2, self.width() - 8, self.ROW - 4)
            if i == self.current:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(k.hover)
                p.drawRoundedRect(r, 5, 5)
            elif i == self.hover:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(theme.alpha(k.hover, .6))
                p.drawRoundedRect(r, 5, 5)
            off = not self._usable(i)
            theme.paint_icon(p, QRectF(r.left() + 12, r.center().y() - 8, 16, 16), glyph,
                             k.text3 if off else k.accentText if i == self.current else k.text2)
            p.setPen(k.text3 if off else k.text if i == self.current else k.text2)
            p.drawText(r.adjusted(40, 0, 0, 0), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), name)
        # the pill
        y = self._y * self.ROW + self.ROW / 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(k.accent)
        p.drawRoundedRect(QRectF(0, y - 8, 3, 16), 1.5, 1.5)
        if self.hasFocus():
            p.setPen(QPen(k.accent, 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(0.75, self.current * self.ROW + 2.75, self.width() - 9.5, self.ROW - 5.5), 5, 5)


def combo(items, width: int = 240) -> QComboBox:
    c = Combo()
    for data, text in items:
        c.addItem(text, data)
    c.setFixedWidth(width)
    return c


# ---------------------------------------------------------------- the page

class SettingsPage(QWidget):
    listening = Signal(bool)            # a key field is waiting for keys: the keys that work everywhere are let go meanwhile

    def __init__(self, settings, engine, notify, keys_failed, pads=None):
        """keys_failed(): the keys Windows wouldn't give us, after the last change (another program has them). pads: the
        controllers (gamepad.Gamepads)."""
        super().__init__()
        self.library = None                 # the clips (MainWindow sets it): backups take collections and stars
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.s, self.engine, self.notify, self.keys_failed = settings, engine, notify, keys_failed
        self.pads = pads
        self._loading = False
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(24, 40, 8, 24)
        sl.setSpacing(16)
        sl.addWidget(theme.label(tr("Settings"), "Title"))
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search settings"))
        self.search.setAccessibleName(tr("Search settings"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(theme.icon("search", "dim"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setFixedWidth(192)
        self.search.textChanged.connect(self._filter)
        self.search.installEventFilter(self)
        sl.addWidget(self.search)
        find = QShortcut(QKeySequence(QKeySequence.StandardKey.Find), self)
        find.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        find.activated.connect(lambda: (self.search.setFocus(), self.search.selectAll()))
        self.sections = SectionList()
        self.sections.chosen.connect(self.show_index)
        sl.addWidget(self.sections)
        sl.addStretch(1)
        root.addWidget(side)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("pageScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        right = QVBoxLayout()
        right.setContentsMargins(0, BAND, 0, 0)          # nothing scrolls under the window's buttons
        right.addWidget(self.scroll)
        root.addLayout(right, 1)
        body = QWidget()
        body.setObjectName("pageBody")
        self.scroll.setWidget(body)
        self.col = QVBoxLayout(body)
        self.col.setContentsMargins(16, 86 - BAND, 32, 32)
        # the rows at most 1100 px wide, beside the sections (as Windows' own Settings): on a full screen a row's
        # words were 1400 px long, and its switch that far from them
        self._width = PageWidth(self.scroll, self.col, 1100, (16, 32), centred=False)
        self.col.setSpacing(8)
        self.heads: dict[str, QWidget] = {}
        self.ctl: dict[str, QWidget] = {}
        self.none_found = theme.label("", "Body", "dim")
        self.none_found.setWordWrap(True)
        self.none_found.hide()
        self.col.addWidget(self.none_found)

        self._video()
        self._screens()
        self._camera()
        self._card()
        self._sound()
        self._replay()
        self._keys()
        self._files()
        self._startup()
        self._appearance()
        self._about()
        self.col.addStretch(1)
        self._spacer = QWidget()                    # room so the last section can scroll to the top
        self.col.addWidget(self._spacer)
        self._parts = self._sections_parts()

        self.scroll.verticalScrollBar().valueChanged.connect(self._follow)
        self._jump = QPropertyAnimation(self.scroll.verticalScrollBar(), b"value", self)
        self._jump.setEasingCurve(QEasingCurve(QEasingCurve.Type.OutCubic))
        self._jumping = False
        self._jump.finished.connect(lambda: setattr(self, "_jumping", False))
        settings.changed.connect(self._changed)
        self.load()

    # ---------------------------------------------------------------- building
    def _section(self, key: str, title: str, text: str = "", group: bool = True) -> Group | None:
        head = QWidget()
        hl = QVBoxLayout(head)
        hl.setContentsMargins(2, 20 if self.heads else 0, 0, 4)
        hl.setSpacing(2)
        hl.addWidget(theme.label(title, "Subtitle"))
        if text:
            t = theme.label(text, "Caption", "dim")
            t.setWordWrap(True)
            hl.addWidget(t)
        self.col.addWidget(head)
        self.heads[key] = head
        if not group:
            return None
        g = Group()
        self.col.addWidget(g)
        return g

    def _toggle(self, key: str, name: str) -> ToggleSwitch:
        t = ToggleSwitch(name=name)
        t.toggled.connect(lambda on: self._set(key, on))
        self.ctl[key] = t
        return t

    def _combo(self, key: str, items, width: int = 240) -> QComboBox:
        c = combo(items, width)
        c.activated.connect(lambda i: self._set(key, c.itemData(i)))
        self.ctl[key] = c
        return c

    def _text(self, key: str, name: str, hint: str, width: int = 300) -> QLineEdit:
        """Words typed in, kept when Enter is pressed or the field is left."""
        e = QLineEdit()
        e.setFixedWidth(width)
        e.setPlaceholderText(hint)
        e.setAccessibleName(name)
        e.setClearButtonEnabled(True)
        e.editingFinished.connect(lambda: self._set(key, e.text().strip()))
        self.ctl[key] = e
        return e

    def _ms(self, key: str, name: str) -> MsSpin:
        w = MsSpin(name)
        w.valueChanged.connect(lambda v: self._set(key, int(v)))
        self.ctl[key] = w
        return w

    def _segmented(self, key: str, items, width: int = 0, snug: bool = False) -> Segmented:
        seg = Segmented([t for _, t in items], snug=snug)
        if width:
            seg.setFixedWidth(max(width, seg.sizeHint().width()))   # wider for longer words
        seg.changed.connect(lambda i: self._set(key, items[i][0]))
        seg.items = items
        self.ctl[key] = seg
        return seg

    def _video(self):
        g = self._section("video", tr("Video"), tr("Applies to instant replay at once, and to recordings started after the change."))
        self.encoder = combo([], 280)
        self.encoder.activated.connect(lambda i: self._set("encoder", self.encoder.itemData(i)))
        self.encoder_row = g.add(Row(tr("Encoder"), "", self.encoder, "lightning"))
        self.codec = combo(CODECS, 280)
        self.codec.activated.connect(lambda i: self._set("codec", self.codec.itemData(i)))
        self.codec_row = g.add(Row(tr("Video format"), "", self.codec, "film"))
        self.quality_row = g.add(Row(tr("Quality"), "", self._segmented("quality", QUALITY, 400, snug=True), "gauge"))
        self.fps_row = g.add(Row(tr("Frame rate"), tr("Frames each second. 60 is smooth for games; 30 makes smaller files. Native "
                                 "follows the screen's refresh rate, up to 240 (Windows' screen capture gives no more)."),
                                 self._combo("fps", fps_items(self.engine), 200), "stopwatch"))
        g.add(Row(tr("Variable frame rate"), tr("A frame only when the picture changes, so a still screen takes almost no room. "
                  "The frame rate above becomes the most there can be. Players are fine with it; some video editors "
                  "aren't."), self._toggle("vfr", tr("Variable frame rate")), "speed"))
        self.hdr_row = g.add(Row(tr("Keep HDR"), "", self._toggle("hdr", tr("Keep HDR")), "hdr"))
        g.add(Row(tr("Size"), tr("Native keeps every pixel of the screen. A smaller size makes smaller files."),
                  self._combo("resolution", [(k, tr("Native") if k == "native" else t) for k, t in RESOLUTIONS], 160), "fit"))
        # Custom: a width and a height of its own, kept a moment after the last change (each starts capture again)
        box = QWidget()
        bl = QHBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(6)
        self._custom_later = QTimer(self, singleShot=True, interval=700, timeout=self._custom_size)
        self.custom_w, self.custom_h = QSpinBox(), QSpinBox()
        for b, name, top in ((self.custom_w, tr("Width"), 7680), (self.custom_h, tr("Height"), 4320)):
            b.setRange(64, top)
            b.setSingleStep(2)
            b.setKeyboardTracking(False)            # typed numbers count once Enter is pressed or the box is left
            b.setAccessibleName(name)
            b.setFixedWidth(92)
            b.valueChanged.connect(lambda _v: self._loading or self._custom_later.start())
        bl.addWidget(self.custom_w)
        bl.addWidget(theme.label("×", "Body", "dim"))
        bl.addWidget(self.custom_h)
        self.custom_row = g.add(Row(tr("Custom size"), tr("Width × height. The picture fits inside it keeping its shape, so "
                                    "nothing is stretched, and it's never made larger than what's recorded."), box, "fit"))
        g.add(Row(tr("Show the mouse pointer"), "", self._toggle("cursor", tr("Show the mouse pointer")), "select"))
        g.add(Row(tr("Show clicks"), tr("For tutorials: a ring where you click, a colour for each button. In recordings of a "
                  "screen or a part of one, and on your screen while capture runs."),
                  self._toggle("show_clicks", tr("Show clicks")), "hand"))
        self.keys_row = g.add(Row(tr("Show keys"), tr("The keys you press, in a corner. Everything typed is shown, passwords "
                                  "too: turn it off before typing one."), None, "keyboard"))
        self.keys_row.add(self._combo("keys_corner", CORNERS, 150))
        self.ctl["keys_corner"].setAccessibleName(tr("Corner for the keys"))
        self.keys_row.add(self._toggle("show_keys", tr("Show keys")))
        g.add(Row(tr("Leave out overlays"), tr("While a game fills the screen, only the game's own window is recorded, so overlay "
                  "windows, notifications and other programs on top of it are left out. Overlays a game draws into its "
                  "own picture, like Steam's, can only be turned off in their own settings. Instant replay starts again "
                  "when a game starts or closes."), self._toggle("game_only", tr("Leave out overlays")), "layers"))
        self.self_switch = ToggleSwitch(name=tr("Record Hindsight's windows"))
        self.self_switch.toggled.connect(lambda on: self._set("hide_from_capture", not on))
        g.add(Row(tr("Record Hindsight's windows"), tr("Off: its window and the preview are left out of recordings, clips and "
                  "screenshots, and of other programs' captures such as screen sharing. On: it's recorded like any other "
                  "window, and can be chosen as the window to capture. Picture in picture is always left out."),
                  self.self_switch, "eye"))
        self._cover_rows(g)
        g.add(Row(tr("Preview on the Capture page"), tr("A live picture of what's captured. It only runs while you can see it."),
                  self._toggle("preview", tr("Preview on the Capture page")), "eye"))
        g.add(Row(tr("Preview smoothness"), tr("How far the preview and picture in picture are behind the screen. Faster uses a "
                  "little more of the processor, only while a preview is showing."),
                  self._combo("preview_fps", [(120, tr("120 fps: 25 ms behind")), (60, tr("60 fps: 50 ms behind")),
                                              (30, tr("30 fps: 85 ms behind"))], 200), "stopwatch"))
        g.add(Row(tr("File type"), tr("MP4 plays everywhere. MKV can still be opened if the PC turns off during a recording."),
                  self._segmented("container", [("mp4", tr("MP4")), ("mkv", tr("MKV"))], 160), "video"))
        self.adv_row = g.add(Row(tr("Advanced encoding"), tr("How the picture is measured out, how often a key picture comes, and "
                                 "speed against quality. The defaults suit most."), None, "settings"))
        self.adv_btn = button(tr("Show"), "ghost", "down")
        self.adv_btn.clicked.connect(lambda: self._set("settings_advanced_open", not self.s["settings_advanced_open"]))
        self.adv_row.add(self.adv_btn)
        self.rate_row = g.add(Row(tr("How it's measured"), "", self._segmented("rate_control", RATES, 360), "gauge"))
        self.mbps_row = g.add(Row(tr("Bitrate"), "", self._combo("enc_mbps", MBPS, 160), "wave"))
        g.add(Row(tr("Key pictures"), tr("Clips and Same quality saves start at one. More often: cuts land closer. Further "
                  "apart: a little smaller files."), self._combo("keyframe_s", KEYS, 240), "flag"))
        self.speed_row = g.add(Row(tr("Speed against quality"), "", self._combo("enc_speed", SPEED_ITEMS, 240), "speed"))
        g.add(Row(tr("B-frames"), tr("Pictures made from the ones before and after: smaller files at the same quality, a little "
                  "more work for the encoder. H.264 and HEVC only."), self._combo("enc_bframes", BFRAMES, 160), "layers"))
        g.add(Row(tr("Look-ahead"), tr("The encoder looks 20 frames ahead to spend the bits better. It takes more of the "
                  "graphics card's memory."), self._toggle("enc_lookahead", tr("Look-ahead")), "eye"))
        self.video_group = g
        self.adv_rows = g.rows_after(self.adv_row)

    def _screens(self):
        g = self._section("screens", tr("Every screen at once"), tr("Choose Every screen on the Capture page to record all your "
                                                             "screens in one video."))
        g.add(Row(tr("Layout"), "", self._combo("layout", LAYOUTS, 240), "grid"))
        self.swap_row = g.add(Row(tr("Picture in picture follows you"), tr("The screen with the window you're using is the big "
                                  "one; the other moves to the corner. Off: the big screen stays the one chosen below."),
                                  self._toggle("pip_swap", tr("Picture in picture follows you")), "pip"))
        self.pip_main = combo([], 330)
        self.pip_main.activated.connect(lambda i: self._set("pip_main", self.pip_main.itemData(i)))
        self.ctl["pip_main"] = self.pip_main
        self.main_row = g.add(Row(tr("The big screen"), "", self.pip_main, "monitor"))
        self.corner_row = g.add(Row(tr("The small screen's corner"), "", self._combo("pip_corner", CORNERS, 160), "pip"))

    def _camera(self):
        g = self._section("camera", tr("Camera"), tr("Your webcam on recordings and clips. It's put in by the processor, which "
                                              "takes a little more of it while it's on."))
        self.cam = combo([("", tr("None"))], 300)
        self.cam.activated.connect(lambda i: self._set("webcam", self.cam.itemData(i) or ""))
        self.cam_row = g.add(Row(tr("Camera"), "", self.cam, "webcam"))
        look = theme.icon_button("refresh", tr("Look for cameras again"))
        look.clicked.connect(self._fill_cams)
        self.cam_row.add(look)
        self.cam_corner_row = g.add(Row(tr("Place"), tr("Drag it anywhere on the picture, or choose a corner. Arrow keys "
                                        "move it too."), None, "pip"))
        self.cam_place = CamPlace(self.s)
        self.cam_place.moved.connect(self._cam_moved)
        self.cam_corner_row.add(self.cam_place)
        self.cam_corner_row.align_top()
        self.cam_corner_row.add(self._combo("webcam_corner", CAM_PLACES, 170))
        self.cam_size_row = g.add(Row(tr("Size"), tr("Its height, against the picture's."),
                                      self._combo("webcam_size", [(15, tr("Small: 15 %")), (25, tr("Medium: 25 %")),
                                                                  (35, tr("Large: 35 %"))], 170), "fit"))
        self.cam_shape_row = g.add(Row(tr("Shape"), tr("Its frame, and a white border around it."),
                                       self._combo("webcam_shape", CAM_SHAPES, 210), "select"))
        self.cam_shape_row.add(self._combo("webcam_border", CAM_BORDERS, 110))
        self.ctl["webcam_border"].setAccessibleName(tr("Border"))
        self.ctl["webcam_border"].setToolTip(tr("A white border around it"))
        self.cam_zoom_row = g.add(Row(tr("Zoom"), tr("Closer in on you: the middle of the camera's picture, made larger."),
                                      self._combo("webcam_zoom", CAM_ZOOMS, 170), "zoom_in"))
        self.cam_mirror_row = g.add(Row(tr("Mirror"), tr("Left and right swapped, as in a mirror."), None, "replace"))
        self.cam_mirror_row.add(self._toggle("webcam_mirror", tr("Mirror the camera")))
        self.cam_key_row = g.add(Row(tr("Background"), "", self._combo("webcam_key", CAM_KEYS, 170), "eyedropper"))
        self.cam_wall_btn = button(tr("Take the wall"))
        self.cam_wall_btn.setToolTip(tr("A picture of the wall behind you, with you out of it"))
        self.cam_wall_btn.clicked.connect(self._take_wall)
        self.cam_key_row.add(self.cam_wall_btn)
        self._wall_count = 0
        self._wall_timer = QTimer(self, interval=1000, timeout=self._wall_tick)
        self.cam_sync_row = g.add(Row(tr("Timing"), tr("Most cameras show you a little late. If your lips move after your "
                                      "voice, move the camera earlier (minus); clap in front of it to check."),
                                      self._ms("sync_cam_ms", tr("Camera timing")), "clock"))
        self._cams: list[str] | None = None

    def _card(self):
        g = self._section("card", tr("Capture card"), tr("A console or another device through a capture card: chosen on the "
                                                  "Capture page, under What's captured."))
        self.card_dev = combo([("", tr("None"))], 300)
        self.card_dev.activated.connect(self._card_pick)
        self.card_row = g.add(Row(tr("Capture card"), "", self.card_dev, "game"))
        look = theme.icon_button("refresh", tr("Look for capture cards again"))
        look.clicked.connect(lambda: self._fill_cams())
        self.card_row.add(look)
        self.card_mode = combo([], 300)
        self.card_mode.activated.connect(lambda i: self._set("card_mode", self.card_mode.itemData(i) or ""))
        self.card_mode_row = g.add(Row(tr("Picture"), tr("What the card sends. The most frames a second first; JPEG takes the "
                                                  "processor more to unpack."), self.card_mode, "video"))
        self.card_audio = combo([], 300)
        self.card_audio.activated.connect(lambda i: self._set("card_audio", self.card_audio.itemData(i) or ""))
        self.card_sound_row = g.add(Row(tr("Sound"), tr("The recording device its sound comes in on, on a track of its own "
                                                 "and in the mix."), self.card_audio, "volume"))
        self.card_sound_row.add(self._toggle("card_sound", tr("Record the capture card's sound")))
        self.card_vol_row = g.add(Row(tr("Its volume"), tr("In recordings and clips."),
                                      self._combo("card_volume", VOLUMES, 120), "volume"))
        self.card_hear_row = g.add(Row(tr("Hear it on this PC"), tr("On Windows' default output, a moment late. It's left out "
                                                            "of PC sound, so it isn't recorded twice."), None,
                                       "headphones"))
        self.card_hear_row.add(self._toggle("card_monitor", tr("Hear the capture card on this PC")))
        self.card_sync_row = g.add(Row(tr("Timing"), tr("If its sound comes before the picture, move it later (plus)."),
                                       self._ms("sync_card_ms", tr("Capture card's sound timing")), "clock"))
        self._card_modes: list | None = None

    def _card_pick(self, i: int):
        name = self.card_dev.itemData(i) or ""
        if not name:
            self._set("card_device", "")
            return
        from . import card
        self.card_dev.setEnabled(False)
        self.card_row.set_text(tr("Getting the capture card ready…"))

        def done(changes: dict, modes: list):
            self.card_dev.setEnabled(True)
            self._card_modes = modes
            for k, v in changes.items():
                self._set(k, v)
            self._card_state()
        card.prepare(name, self, done)

    def _card_state(self):
        """The card's rows: its list, its pictures (asked once a page is shown), its sound's devices."""
        cur = self.s["card_device"] or ""
        names = list(self._cams or [])
        if cur and cur not in names:
            names.append(cur)
        self.card_dev.blockSignals(True)
        self.card_dev.clear()
        self.card_dev.addItem(tr("None"), "")
        for n in names:
            self.card_dev.addItem(n if (self._cams is None or n in self._cams) else tr("{n} (not found)", n=n), n)
        self.card_dev.setCurrentIndex(max(0, self.card_dev.findData(cur)))
        self.card_dev.blockSignals(False)
        captured = self.s["source"] == "card"
        self.card_row.set_text("" if not cur else tr("Captured now.") if captured else
                               tr("Not captured now: choose Capture card on the Capture page."))
        modes = self._card_modes
        if cur and modes is None:
            self._card_modes = []
            import threading

            def work():
                found = sources.card_modes(cur)
                QTimer.singleShot(0, self, lambda: (setattr(self, "_card_modes", found), self._card_state()))
            threading.Thread(target=work, daemon=True).start()
        self.card_mode.blockSignals(True)
        self.card_mode.clear()
        self.card_mode.addItem(tr("As the card gives it"), "")
        for m in self._card_modes or []:
            self.card_mode.addItem(sources.mode_label(m), sources.mode_key(m))
        if self.s["card_mode"] and self.card_mode.findData(self.s["card_mode"]) < 0:
            from .engine import card_mode
            m = card_mode(self.s)                       # chosen before, not offered now (the card isn't there)
            self.card_mode.addItem(sources.mode_label(m) if m else self.s["card_mode"], self.s["card_mode"])
        self.card_mode.setCurrentIndex(max(0, self.card_mode.findData(self.s["card_mode"])))
        self.card_mode.blockSignals(False)
        devs = audio.devices(False)
        self.card_audio.blockSignals(True)
        self.card_audio.clear()
        self.card_audio.addItem(tr("Choose its sound"), "")
        for x in devs:
            self.card_audio.addItem(x.name, x.id)
        self.card_audio.setCurrentIndex(max(0, self.card_audio.findData(self.s["card_audio"])))
        self.card_audio.setToolTip(self.card_audio.currentText())
        self.card_audio.blockSignals(False)
        for r in (self.card_mode_row, self.card_sound_row, self.card_vol_row, self.card_hear_row, self.card_sync_row):
            r.setEnabled(bool(cur))
        on = bool(self.s["card_sound"]) and bool(cur)
        for r in (self.card_vol_row, self.card_hear_row, self.card_sync_row):
            r.setEnabled(on)

    def _sound(self):
        g = self._section("sound", tr("Sound"))
        self.sys_dev = Combo()
        self.sys_dev.setFixedWidth(300)
        self.sys_dev.activated.connect(lambda i: self._set("system_audio_device", i))
        r = g.add(Row(tr("PC sound"), tr("Games, calls and everything else the PC plays."), None, "volume"))
        r.add(self.sys_dev)
        r.add(self._toggle("system_audio", tr("Record PC sound")))
        self.mic_dev = Combo()
        self.mic_dev.setFixedWidth(300)
        self.mic_dev.activated.connect(lambda i: self._set("mic_audio_device", i))
        r = g.add(Row(tr("Microphone"), tr("Your voice. Test it on the Microphone page."), None, "mic"))
        r.add(self.mic_dev)
        r.add(self._toggle("mic", tr("Record the microphone")))
        g.add(Row(tr("Microphone side"), tr("Many USB microphones send sound on one side only. Automatic finds it."),
                  self._combo("mic_channel", MIC_SIDES), "headphones"))
        self.mic2_dev = Combo()
        self.mic2_dev.setFixedWidth(300)
        self.mic2_dev.activated.connect(lambda i: self._set("mic2_audio_device", i))
        r = g.add(Row(tr("Second microphone"), tr("A guest's, or a second headset: on a track of its own, and in the mix."),
                      None, "mic"))
        r.add(self.mic2_dev)
        self.mic2_switch = self._toggle("mic2", tr("Record the second microphone"))
        r.add(self.mic2_switch)
        self.monitor_row = g.add(Row(tr("Hear my microphone"), tr("While Hindsight captures, your microphone plays on Windows' "
                                     "default output a moment late, as it's recorded. Use headphones, or the speakers "
                                     "echo into it. Hindsight's own sound is left out of PC sound then, so your voice "
                                     "isn't in it twice."), None, "headphones"))
        self.monitor_row.add(self._combo("mic_monitor_volume", VOLUMES, 100))
        self.monitor_row.add(self._toggle("mic_monitor", tr("Hear my microphone")))
        r = g.add(Row(tr("Timing"), tr("If a sound is heard before or after the picture, move it: plus is later, minus "
                      "earlier. The game's and programs' tracks go with PC sound."), None, "clock"))
        for key, name in (("sync_system_ms", tr("PC sound")), ("sync_mic_ms", tr("Microphone")), ("sync_mic2_ms", tr("Mic 2"))):
            lab = theme.label(name, "Caption", "dim")
            r.add(lab)
            spin = self._ms(key, tr("{name} timing", name=name))
            spin.setFixedWidth(96)
            r.add(spin)
            if key == "sync_mic2_ms":
                self.mic2_sync = (lab, spin)
        g.add(Row(tr("Take background noise out"), tr("Gentle takes steady hiss out. Strong takes fans, keyboards and hum out "
                  "too, with a model trained on voices (a little more work for the processor)."),
                  self._combo("mic_noise", [("off", tr("Leave it in")), ("light", tr("Gentle")), ("strong", tr("Strong"))], 160),
                  "equalizer"))
        self.gate_row = g.add(Row(tr("Noise gate"), "", self._toggle("mic_gate", tr("Noise gate")), "mic"))
        g.add(Row(tr("Even out my voice"), tr("Quiet words louder, loud ones not clipped."),
                  self._toggle("mic_even", tr("Even out my voice")), "wave"))
        self.tone_row = g.add(Row(tr("Voice tone"), tr("Less rumble cuts desk knocks and hum. Clearer adds a little presence. "
                                  "Softer s turns sharp s and sh sounds down."), None, "equalizer"))
        self.tone_boxes = {}
        for key, name in (("rumble", tr("Less rumble")), ("clear", tr("Clearer")), ("deess", tr("Softer s"))):
            box = QCheckBox(name)
            box.toggled.connect(lambda _on: self._tone_set())
            self.tone_boxes[key] = box
            self.tone_row.add(box)
        g.add(Row(tr("Lower the game while you talk"), tr("In the track with PC sound and the microphone together, PC sound "
                  "goes down while you're heard. The tracks of their own stay as they were."),
                  self._toggle("duck", tr("Lower the game while you talk")), "volume"))
        self.mute_row = g.add(Row(tr("Microphone off"), "", self._toggle("mic_muted", tr("Microphone off")), "mic_off"))
        self.ptt_row = g.add(Row(tr("Push to talk"), tr("The microphone is heard only while you hold a key or a mouse side "
                                 "button, and a quarter of a second after you let go."), None, "mic"))
        self.ptt_key = KeyField(mouse=True)
        self.ptt_key.setFixedWidth(184)
        self.ptt_key.keysChanged.connect(lambda v: self._set("ptt_key", v))
        self.ptt_key.listening.connect(self.listening)
        self.ctl["ptt_key"] = self.ptt_key
        self.ptt_row.add(self.ptt_key)
        self.ptt_row.add(self._toggle("ptt", tr("Push to talk")))
        g.add(Row(tr("Separate sound tracks"), tr("Saves the mix, PC sound and microphone as tracks of their own, so you can "
                  "change the balance later. Players play the mix."), self._toggle("separate_tracks", tr("Separate sound tracks")),
                  "layers"))
        self.game_row = g.add(Row(tr("The game on its own track"), tr("The program you play: the one in full screen, or in front "
                                  "and playing sound. When you capture a window, that window's program."),
                                  self._toggle("game_track", tr("The game on its own track")), "game"))
        self.programs_row = g.add(Row(tr("Each program on its own track"), "", None, "apps"))
        self.slots_combo = self._combo("program_slots", SLOTS, 150)
        self.programs_row.add(self.slots_combo)
        self.programs_row.add(self._toggle("program_tracks", tr("Each program on its own track")))
        self._tracks_state()
        self.bitrate_row = g.add(Row(tr("Sound quality"), tr("AAC, as games and video sites use it."),
                                     self._combo("audio_bitrate", BITRATES), "wave"))
        g.add(Row(tr("Lossless sound"), tr("FLAC: the sound exactly as captured, about five times larger. Some players and "
                  "sites can't play it; saving a part to share makes AAC of it again."),
                  self._toggle("audio_lossless", tr("Lossless sound")), "wave"))
        self._sound_state()

    def _auto_state(self):
        """Loud moments' own choices: shown while it's on."""
        for row in self.auto_rows:
            self.replay_group.set_visible(row, bool(self.s["auto_clip"]))

    # ---------------------------------------------------------------- tracks of their own
    def _tracks_state(self):
        on = bool(self.s["separate_tracks"])
        for w in (self.game_row, self.programs_row):
            w.setEnabled(on)
        self.programs_row.set_text(
            tr("Every program under PC sound on the Capture page (found there, or added), as many at a time as chosen. "
            "In the clip editor each can be heard on its own, turned down or left out. PC sound still has everything.")
            if on else tr("Turn on separate sound tracks first."))

    def _sound_state(self):
        """What depends on other sound settings: the bitrate (not for lossless), the second microphone's switch and
        timing (a microphone chosen, and on)."""
        self.bitrate_row.setEnabled(not self.s["audio_lossless"])
        has = bool(self.s["mic2_device"])
        self.mic2_switch.setEnabled(has)
        for w in self.mic2_sync:
            w.setEnabled(has and bool(self.s["mic2"]))

    def _replay(self):
        g = self._section("replay", tr("Instant replay"), tr("While it's on, the last minutes are kept on the disk and replaced as "
                                                      "time goes on. Nothing is saved until you save a clip."))
        g.add(Row(tr("Turn on when Hindsight starts"), "", self._toggle("replay_on_start", tr("Turn on instant replay at start")),
                  "replay"))
        self.replay_len = combo(REPLAY_LENGTHS + [(-1, tr("Custom…"))], 160)
        self.replay_len.setAccessibleName(tr("Keep the last"))
        self.replay_len.activated.connect(self._replay_pick)
        self.replay_custom = DurationSpin()
        self.replay_custom.setAccessibleName(tr("Custom length, in minutes and seconds"))
        self.replay_custom.setToolTip(tr("Minutes and seconds (2:30), or hours (1:00:00)"))
        self.replay_custom.valueChanged.connect(lambda v: self._set("replay_seconds", int(v)))
        keep = self.replay_custom.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self.replay_custom.setSizePolicy(keep)
        self.replay_len_row = g.add(Row(tr("Keep the last"), "", None, "clock"))
        self.replay_len_row.add(self.replay_custom)
        self.replay_len_row.add(self.replay_len)
        g.add(Row(tr("Keep what happens next"), tr("A clip goes on this long after you press its key, then it's saved."),
                  self._combo("save_after_s", AFTER, 160), "stopwatch"))
        g.add(Row(tr("Save loud moments by themselves"), tr("A shout or an explosion saves a clip of it, with a marker where "
                  "it got loud. Loud is measured against what was usual in the last minute, so quiet and loud games "
                  "both work."), self._toggle("auto_clip", tr("Save loud moments by themselves")), "volume"))
        self.replay_group = g
        self.auto_rows = [
            g.add(Row(tr("Listen to"), "", self._combo("auto_clip_source", AUTO_SOURCE, 240), "mic").nest()),
            g.add(Row(tr("What counts as loud"), "", self._combo("auto_clip_sensitivity", AUTO_SENS, 240), "volume").nest()),
            g.add(Row(tr("Length of those clips"), tr("Two thirds of it before the moment, a third after."),
                      self._combo("auto_clip_seconds", AUTO_LEN, 160), "clock").nest())]
        self._auto_state()
        g.add(Row(tr("Only while you play"), tr("A game is a program that fills the screen in front, or one you add below. "
                  "Instant replay stops a minute after the game closes; a recording stops when it does."),
                  self._combo("play_mode", PLAY, 280), "game"))
        g.add(Row(tr("Count as games"), tr("Programs that count even in a window. Their file names, with commas between."),
                  self._text("games_add", tr("Count as games"), "game.exe, another.exe"), "game"))
        g.add(Row(tr("Never count as games"), tr("Programs that fill the screen but aren't games. Browsers and video players "
                  "never count."), self._text("games_skip", tr("Never count as games"), "app.exe"), "eye_off"))
        self.games_row = g.add(Row(tr("Settings for each game"), tr("A frame rate, quality or size of its own, used while the "
                                   "game runs. Capture starts again with them when it starts and closes (a recording "
                                   "takes them when it ends)."), None, "game"))
        add = button(tr("Add a game…"), icon="add")
        add.setAccessibleName(tr("Add a game with settings of its own"))
        self.games_row.add(add)
        from .gameprofiles import GameList
        self.game_list = GameList(self.s)
        add.clicked.connect(lambda: self.game_list.add_menu(add))
        g.lay.addWidget(self.game_list)
        g.extra[self.games_row] = self.game_list
        g.add(Row(tr("Ask before it starts over"), tr("Most changes keep what instant replay holds. A new size, frame rate, "
                  "quality, encoder or sound tracks can't be joined to it, so the replay starts over and lets it go: "
                  "you're asked first, with a way to save it as a clip."),
                  self._toggle("ask_replay_restart", tr("Ask before instant replay starts over")), "warning"))
        self.memory_row = g.add(Row(tr("Keep it in memory"), "", None, "drive"))
        self.memory_row.add(self._combo("replay_memory_gb", MEMORY, 150))
        self.memory_row.add(self._toggle("replay_memory", tr("Keep instant replay in memory")))
        self.buffer_row = g.add(Row(tr("Kept on"), "", None, "drive"))
        self.default_buffer = button(tr("Use the usual place"), "ghost")
        self.default_buffer.clicked.connect(lambda: self._set("buffer_folder", ""))
        self.buffer_row.add(self.default_buffer)
        change = button(tr("Change…"))
        change.setAccessibleName(tr("Change where instant replay is kept"))
        change.clicked.connect(self._choose_buffer)
        self.buffer_row.add(change)

    def _buffer_text(self):
        root = self.engine.buffer_root()
        try:
            free = shutil.disk_usage(root.anchor or root).free / 1e9
            space = tr("  ·  {free:.0f} GB free", free=free) if free >= 10 else tr("  ·  {free:.1f} GB free", free=free)
        except OSError:
            space = ""
        mem = bool(self.s["replay_memory"])
        self.buffer_row.set_text(f"{root}{space}\n" + (
            tr("Kept in memory instead (above). Only recordings, AV1, HDR and lossless sound are written here.") if mem else
            tr("While instant replay is on, it's written here all the time. A fast drive with room to spare is best: on a "
            "slow one, saving a clip can hold up the whole PC.")))
        self.default_buffer.setVisible(bool(self.s["buffer_folder"]))
        used = self.engine.mem_used() / 1024 ** 3
        self.memory_row.set_text(tr("Instead of the disk, for people who mind wear on an SSD: nothing is written until you "
                                 "save a clip. It takes that much memory while it's on; a long replay at a high quality "
                                 "may keep less than its length. H.264 and HEVC.") +
                                 (tr(" Now {used:.1f} GB.", used=used) if mem and used > 0.05 else ""))

    def _choose_buffer(self):
        start = self.s["buffer_folder"] or str(self.engine.buffer_root())
        d = QFileDialog.getExistingDirectory(self, tr("Where instant replay is kept"), start)
        if not d:
            return
        try:
            test = os.path.join(d, ".eg-write-test")
            with open(test, "w") as f:
                f.write("")
            os.remove(test)
        except OSError:
            self.notify(tr("Hindsight can't write in that folder. Choose another one."), "bad")
            return
        self._set("buffer_folder", os.path.normpath(d))

    def _replay_pick(self, i: int):
        v = self.replay_len.itemData(i)
        if v == -1:                                     # Custom…: the field beside it, with the length there is now
            self.replay_custom.blockSignals(True)
            self.replay_custom.setValue(int(self.s["replay_seconds"]))
            self.replay_custom.blockSignals(False)
            self.replay_custom.show()
            self.replay_custom.setFocus()
            self.replay_custom.selectAll()
        else:
            self._set("replay_seconds", v)

    def _replay_show(self):
        v = int(self.s["replay_seconds"])
        i = self.replay_len.findData(v)
        custom = i < 0 or (self.replay_custom.isVisible() and self.replay_custom.hasFocus())
        self.replay_len.setCurrentIndex(self.replay_len.count() - 1 if custom else i)
        self.replay_custom.blockSignals(True)
        self.replay_custom.setValue(v)
        self.replay_custom.blockSignals(False)
        self.replay_custom.setVisible(custom)

    def _keys(self):
        self._section("keys", tr("Keys"), tr("Click one, then press the new keys: any key, alone or with Ctrl, Alt, Shift or Win. "
                                      "Keys another action has are moved to this one. Esc leaves it as it was; × turns "
                                      "it off."), group=False)
        self.key_rows: dict[str, Row] = {}
        self.key_backs: dict[str, QWidget] = {}
        for i, (scope, title) in enumerate(KEY_GROUPS):
            sub = theme.label(title, "Strong")
            sub.setProperty("over_group", True)
            sub.setContentsMargins(2, 8 if i else 0, 0, 2)
            self.col.addWidget(sub)
            g = Group()
            self.col.addWidget(g)
            for a in hotkeys.ACTIONS:
                if a.scope != scope:
                    continue
                f = KeyField()
                f.setFixedWidth(184)
                f.keysChanged.connect(lambda v, k=a.setting: self._key_changed(k, v))
                f.listening.connect(self.listening)
                self.ctl[a.setting] = f
                row = g.add(Row(a.title, a.text, f))
                self.key_rows[a.setting] = row
                # back to the usual keys, beside each one; shown only when they were changed, its place kept
                usual = tr("Use the usual keys: {show}", show=hotkeys.show(a.default)) if a.default else tr("Use the usual: none")
                back = theme.icon_button("refresh", usual)
                back.setAccessibleName(tr("Use the usual keys for {lower}", lower=a.title.lower()))
                back.setCursor(Qt.CursorShape.PointingHandCursor)
                back.clicked.connect(lambda _=False, a=a: self._key_default(a))
                keep = back.sizePolicy()
                keep.setRetainSizeWhenHidden(True)
                back.setSizePolicy(keep)
                self.key_backs[a.setting] = row.add(back)
        reset = button(tr("Use the usual keys"), "ghost", "refresh")
        reset.clicked.connect(self._reset_keys)
        r = QWidget()
        rl = QHBoxLayout(r)
        rl.setContentsMargins(0, 4, 0, 0)
        rl.addStretch(1)
        rl.addWidget(reset)
        self.col.addWidget(r)
        # the controller's buttons, for the keys that work everywhere
        self.pad_rows: dict[str, Row] = {}
        if self.pads is None:
            return
        sub = theme.label(tr("Controller"), "Strong")
        sub.setProperty("over_group", True)
        sub.setContentsMargins(2, 8, 0, 0)
        self.col.addWidget(sub)
        self.pad_note = theme.label("", "Caption", "dim")
        self.pad_note.setProperty("over_group", True)
        self.pad_note.setWordWrap(True)
        self.pad_note.setContentsMargins(2, 0, 0, 2)
        self.col.addWidget(self.pad_note)
        g = Group()
        self.col.addWidget(g)
        for a in hotkeys.ACTIONS:
            if a.scope != hotkeys.EVERYWHERE:
                continue
            f = PadField(self.pads)
            f.setFixedWidth(184)
            f.buttonsChanged.connect(lambda v, k="pad_" + a.setting: self._pad_changed(k, v))
            self.ctl["pad_" + a.setting] = f
            self.pad_rows["pad_" + a.setting] = g.add(Row(a.title, "", f))
        self.pads.connected.connect(lambda _: self._pad_text())
        self._pad_text()
        self._history_rows()

    def _history_rows(self):
        """The controller's command history (padlog, padview): on or off, live on the screen, how it looks."""
        from . import padlog, padview
        sub = theme.label(tr("Command history"), "Strong")
        sub.setProperty("over_group", True)
        sub.setContentsMargins(2, 8, 0, 0)
        self.col.addWidget(sub)
        note = theme.label(tr("As fighting games show it in training mode: each change of the controller on a line of its "
                              "own, the newest on top, with how many frames it lasted. Kept with every clip and recording "
                              "(never drawn into them), so the clip editor can show it and save it into a video."),
                           "Caption", "dim")
        note.setProperty("over_group", True)
        note.setWordWrap(True)
        note.setContentsMargins(2, 0, 0, 2)
        self.col.addWidget(note)
        g = Group()
        self.col.addWidget(g)
        self.inputs_group = g
        on = Row(tr("Keep a command history"), tr("The controller is read a thousand times a second while this is on, so "
                 "a button held for a single frame is caught. With a controller in it takes about 1 % of one processor "
                 "core; with none, nothing."), self._toggle("inputs_on", tr("Keep a command history")), "history")
        if not padlog.Log.available():
            on.setEnabled(False)
            on.set_error(tr("Hindsight's controller reader (egcore.dll) is missing: install Hindsight again."))
        g.add(on)
        sides = [("left", tr("Left")), ("right", tr("Right"))]
        self.inputs_rows = [
            g.add(Row(tr("Show it while playing"), tr("At the side of the screen, over the game. It can't be clicked and "
                      "it's never in a clip."), self._toggle("inputs_live", tr("Show it while playing")), "eye").nest()),
            g.add(Row(tr("Side of the screen"), "", self._combo("inputs_live_side", sides, 200)).nest()),
            g.add(Row(tr("Size"), "", self._combo("inputs_live_size", [(k, n) for k, n, _ in padview.SIZES], 200)).nest()),
            g.add(Row(tr("Directions"), tr("Arrows, or the numbers fighting games write moves in (5 is neutral, 6 is "
                      "forward, 2 is down), as if facing right."), self._combo("inputs_notation", padview.NOTATIONS, 200),
                      "up")),
        ]
        looks = Row(tr("Button pictures"), tr("Xbox, PlayStation shapes or plain names to start from; any button can "
                    "have words (LP, MK…) or a picture of your own."), None, "image")
        looks.add(self._combo("inputs_set", padview.SETS, 200))
        change = button(tr("Change…"), "ghost")
        change.setAccessibleName(tr("Change the button pictures"))
        change.clicked.connect(self._button_looks)
        looks.add(change)
        g.add(looks)
        self.inputs_rows.append(looks)
        self._inputs_state()

    def _cover_rows(self, g):
        """Hide windows: on or off, and the programs it covers (added from the open ones, or any program file)."""
        from . import covers
        on = Row(tr("Hide windows"), tr("Programs you choose (a chat, a browser, a password manager) are covered in "
                 "recordings, instant replay and screenshots wherever they are on the screen, following them as they "
                 "move. Only what can be seen is covered: a window on top of them isn't. The picture is then made on the "
                 "processor, as with the camera: with a graphics card's encoder about a third of a core at 1080p 60 fps, "
                 "and up to a fifth more while large windows are covered."),
                 self._toggle("cover_on", tr("Hide windows")), "eye_off")
        if not covers.available():
            on.setEnabled(False)
            on.set_error(tr("Hindsight's window follower (egcore.dll) is missing: install Hindsight again."))
        self.cover_group = g
        g.add(on)
        box = QWidget()
        bl = QHBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(6)
        add = button(tr("Add…"), "ghost", "add")
        add.setAccessibleName(tr("Add a program to hide"))
        add.clicked.connect(lambda: self._cover_menu(add, True))
        self.cover_remove = button(tr("Remove…"), "ghost", "minus")
        self.cover_remove.setAccessibleName(tr("Stop hiding a program"))
        self.cover_remove.clicked.connect(lambda: self._cover_menu(self.cover_remove, False))
        bl.addWidget(add)
        bl.addWidget(self.cover_remove)
        self.cover_list = g.add(Row(tr("Programs"), "", box, "apps").nest())
        self._cover_state()

    @staticmethod
    def _program_name(exe: str) -> str:
        return os.path.splitext(exe)[0]

    def _cover_state(self):
        rows = getattr(self, "cover_list", None)
        if rows is None:
            return
        progs = [p for p in (self.s["cover_programs"] or []) if isinstance(p, str)]
        self.cover_group.set_visible(self.cover_list, bool(self.s["cover_on"]))
        self.cover_list.set_text(", ".join(self._program_name(p) for p in progs) if progs else
                                 tr("None yet: add the programs to hide."))
        self.cover_remove.setEnabled(bool(progs))

    def _cover_menu(self, anchor, adding: bool):
        """Adding: the programs with a window open now, and any program file; removing: those chosen."""
        progs = [p for p in (self.s["cover_programs"] or []) if isinstance(p, str)]
        chosen = {p.lower() for p in progs}
        m = QMenu(self)
        acts = {}
        if adding:
            seen = {}
            for w in sources.windows():
                exe = os.path.basename(w.exe) if w.exe else ""
                if exe.lower() == "applicationframehost.exe":
                    continue                    # a Store app not running now (minimized): its frame is every app's
                if exe and exe.lower() not in chosen and exe.lower() not in {k.lower() for k in seen}:
                    seen[exe] = w.icon
            for exe in sorted(seen, key=str.lower):
                a = m.addAction(seen[exe], self._program_name(exe)) if seen[exe] else m.addAction(self._program_name(exe))
                acts[a] = exe
            if not acts:
                m.addAction(tr("No other program has a window open")).setEnabled(False)
            m.addSeparator()
            browse = m.addAction(theme.icon("folder"), tr("Choose a program file…"))
        else:
            browse = None
            for exe in progs:
                acts[m.addAction(self._program_name(exe))] = exe
        m.aboutToShow.connect(lambda: theme.round_popup(m))
        got = m.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))
        if got is None:
            return
        if got is browse:
            path, _ = QFileDialog.getOpenFileName(self, tr("A program to hide"), os.environ.get("ProgramFiles", ""),
                                                  tr("Programs (*.exe)"))
            if not path:
                return
            exe = os.path.basename(path)
        elif got in acts:
            exe = acts[got]
        else:
            return
        new = [p for p in progs if p.lower() != exe.lower()] if not adding else \
            progs + ([exe] if exe.lower() not in chosen else [])
        self.s.set("cover_programs", new)

    def _inputs_state(self):
        rows = getattr(self, "inputs_rows", None)
        if not rows:
            return
        on = bool(self.s["inputs_on"])
        for r in rows[:3]:
            self.inputs_group.set_visible(r, on)
        live = on and bool(self.s["inputs_live"])
        for r in rows[1:3]:
            self.inputs_group.set_visible(r, live)

    def _button_looks(self):
        from .padlooks import ButtonLooks
        d = getattr(self, "_looks", None)
        if d is not None:
            try:
                d.raise_()
                d.activateWindow()
                return
            except RuntimeError:                # closed (deleted on close)
                pass
        self._looks = ButtonLooks(self.window(), self.s, getattr(self, "inputs", None))
        self._looks.destroyed.connect(lambda: setattr(self, "_looks", None))
        self._looks.show()

    def _pad_text(self):
        state = (tr("A controller is connected.") if self.pads.any_connected else
                 tr("No controller is connected now.") if self.pads.dll is not None else
                 tr("Windows' controller support (XInput) isn't on this PC."))
        self.pad_note.setText(tr("Xbox controllers and others that work like one. Click a field, then press buttons together "
                              "on the controller: hold View with another button, so the game doesn't act on it too. ")
                              + state)

    def _pad_changed(self, key: str, value: str):
        """New controller buttons; the same buttons for another action are taken from it (said, with Undo)."""
        row = self.pad_rows[key]
        row.set_error("")
        before = {key: self.s[key]}
        others = [k for k in self.pad_rows if k != key and value and self.s[k] == value]
        for k in others:
            before[k] = self.s[k]
            self.s.set(k, "")
        self.s.set(key, value)
        if others:
            names = " and ".join(f"“{hotkeys.ACTION[k[4:]].title}”" for k in others)
            self.notify(tr("{value} is now for “{title}”. Taken from {names}, which has no buttons now.", value=value, title=hotkeys.ACTION[key[4:]].title, names=names), "info", tr("Undo"), lambda: [self.s.set(k, v) for k, v in before.items()])

    def _files(self):
        g = self._section("files", tr("Files"))
        self.folder_row = g.add(Row(tr("Save in"), "", None, "folder"))
        change = button(tr("Change…"))
        change.clicked.connect(self._choose_folder)
        show = button(tr("Open"), None, "folder_open")
        show.clicked.connect(lambda: os.startfile(str(self.s.output_folder())))
        self.folder_row.add(show)
        self.folder_row.add(change)
        self.default_folder = button(tr("Use Videos"), "ghost")
        self.default_folder.clicked.connect(lambda: self._set("folder", ""))
        self.folder_row.add(self.default_folder)
        g.add(Row(tr("Inside it"), tr("Clips, Recordings, Screenshots, Microphone and Exports each have their own folder."),
                  None, "grid"))
        g.add(Row(tr("Copy screenshots"), tr("Each screenshot goes on the clipboard as well, ready to paste in a chat."),
                  self._toggle("screenshot_copy", tr("Copy screenshots")), "copy"))
        self.storage_row = g.add(Row(tr("Keep clips and recordings under"), tr("When there's more, the oldest go to the Recycle "
                                     "Bin. Starred ones always stay."), self._combo("storage_gb", STORAGE, 200), "drive"))
        g.add(Row(tr("Keep them for"), tr("Older ones go to the Recycle Bin. Starred ones always stay."),
                  self._combo("storage_days", AGES, 200), "clock"))
        g.add(Row(tr("Long recordings"), tr("In parts, one recording is many files: a fault can't take hours with it, and each "
                  "is easier to send. Nothing is lost or doubled between them."), self._combo("split", SPLIT, 240), "video"))

    def _language_chosen(self):
        """A language takes effect at the next start: said in that language, with a restart to go with it."""
        want = i18n.would_use(self.s["language"])
        if want == i18n.code:
            return
        say = i18n.tr_in(want, "Hindsight shows its words in {language} once it starts again.",
                         language=i18n.language_name(want))
        restart = getattr(self, "restart", None)
        if restart is not None:
            self.notify(say, "info", i18n.tr_in(want, "Restart now"), restart)
        else:
            self.notify(say, "info")

    def _startup(self):
        g = self._section("startup", tr("Startup and messages"))
        self.autostart_row = g.add(Row(tr("Start with Windows"), tr("Hindsight waits in the tray, so instant replay is ready "
                                       "when you play."), None, "home"))
        self.autostart = ToggleSwitch(name=tr("Start with Windows"))
        self.autostart.toggled.connect(self._autostart)
        self.autostart_row.add(self.autostart)
        self.min_row = g.add(Row(tr("Start in the tray"), tr("No window when it starts with Windows."),
                                 self._toggle("start_minimized", tr("Start in the tray")), "eye_off"))
        g.add(Row(tr("Keep running when the window is closed"), tr("Closing the window leaves Hindsight in the tray, with its "
                  "keys working. Quit from the tray's menu."), self._toggle("close_to_tray", tr("Keep running in the tray")), "pin"))
        g.add(Row(tr("A clip open when the window goes"), tr("When the window is closed or minimized with a clip open in "
                  "the editor: it stops, and Hindsight opens again on Capture or the clips. Your changes to it are "
                  "kept."), self._combo("hide_clip", HIDE_CLIP, 260), "film"))
        g.add(Row(tr("Show a message on the screen"), tr("A small note in the corner when a clip, recording or screenshot is "
                  "saved. It doesn't take the keyboard or the mouse from your game."),
                  self._toggle("notify_overlay", tr("Show a message on the screen")), "info"))
        g.add(Row(tr("Play a sound"), tr("A short, quiet chime when something is saved."),
                  self._toggle("notify_sound", tr("Play a sound")), "volume"))
        g.add(Row(tr("Show the frame rate"), tr("How many new pictures a second the game in front draws, up to your screen's "
                  "refresh rate. Not over games in exclusive full screen. It's never in a clip."),
                  self._toggle("fps_counter", tr("Show the frame rate")), "speed"))
        g.add(Row(tr("Frame rate's corner"), "", self._combo("fps_corner", FPS_CORNERS, 200), "fit"))

    def _appearance(self):
        g = self._section("appearance", tr("Appearance"))
        langs = [(c, n if c else tr(n)) for c, n in i18n.LANGUAGES]
        self.lang_box = self._combo("language", langs, 240)
        self.lang_box.activated.connect(lambda _i: self._language_chosen())
        g.add(Row(tr("Language"), tr("The words Hindsight shows. The language of Windows is used when it's one of these; "
                  "otherwise English."), self.lang_box, "globe"))
        g.add(Row(tr("Theme"), "", self._segmented("theme", [(k, tr(v)) for k, v in theme.THEMES.items()], 380),
                  "palette"))
        r = g.add(Row(tr("Accent colour"), tr("Buttons, the recording light and what's chosen."), None, "palette"))
        self.swatches: list[Swatch] = []
        for key, (name, colour) in theme.ACCENTS.items():
            sw = Swatch(key, tr(name), colour)
            sw.clicked.connect(lambda _=False, k=key: self._set("accent", k))
            self.swatches.append(sw)
            r.add(sw)

    def _about(self):
        g = self._section("about", tr("About"))
        self.about_row = g.add(Row(tr("Hindsight {VERSION}", VERSION=VERSION), "", None, "info"))
        data = button(tr("Open the settings folder"), "ghost", "folder_open")
        data.clicked.connect(lambda: os.startfile(str(paths.data_dir())))
        self.about_row.add(data)
        self.backup_row = g.add(Row(tr("Back up your settings"), tr("Every setting, key and sound filter, each game's settings, "
                                    "your collections and stars, in one file to keep or take to another PC."), None, "save"))
        b_save = button(tr("Back up…"), "ghost")
        b_save.setAccessibleName(tr("Back up your settings"))
        b_save.clicked.connect(self._backup)
        b_load = button(tr("Restore…"), "ghost")
        b_load.setAccessibleName(tr("Restore settings from a backup"))
        b_load.clicked.connect(self._restore)
        self.backup_row.add(b_save)
        self.backup_row.add(b_load)
        from . import crashlog, updates
        self.problems_row = g.add(Row(tr("When something goes wrong"), tr("Hindsight writes what happened in a log on this "
                                      "PC; nothing is sent. Attach it when you report a problem."), None, "help"))
        logs = button(tr("Open the log folder"), "ghost", "folder_open")
        logs.clicked.connect(lambda: os.startfile(str(crashlog.folder())))
        self.problems_row.add(logs)
        report = button(tr("Report a problem"), "ghost", "link")
        report.setToolTip(updates.ISSUES)
        report.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(updates.ISSUES)))
        self.problems_row.add(report)
        if updates.URL:
            self.update_row = g.add(Row(tr("Look for updates"), tr("Once a day Hindsight asks whether there's a newer version. "
                                        "Only that question leaves your PC (and the download, when there is one)."),
                                        self._toggle("update_check", tr("Look for updates")), "update"))
            now = button(tr("Look now"), "ghost")
            now.clicked.connect(lambda: updates.updater and updates.updater.check(quiet=False))
            self.update_row.add(now)
            self.update_auto_row = g.add(Row(
                tr("Install updates by themselves"),
                tr("A newer version is downloaded in the background, checked against Hindsight's release key, and "
                "installed the next time Hindsight starts, your settings kept. Never during a recording.")
                if updates.can_install() else tr("Hindsight runs from its source here: updates come with git."),
                self._toggle("update_auto", tr("Install updates by themselves")), "download"))
            self.update_status = theme.label("", "Caption", "accent")
            self.update_status.setWordWrap(True)
            self.update_auto_row._col.addWidget(self.update_status)
            self.update_status.hide()
            QTimer.singleShot(0, self._update_hook)

    def _backup(self):
        from . import backup
        start = str(Path.home() / "Documents" / f"Hindsight settings {time.strftime('%Y-%m-%d')}.json")
        path, _ = QFileDialog.getSaveFileName(self.window(), tr("Back up your settings"), start, tr("Settings (*.json)"))
        if not path:
            return
        err = backup.save(path, self.s, self.library)
        if err:
            self.notify(tr("The backup couldn't be saved: {err}", err=err), "bad")
        else:
            self.notify(tr("Settings backed up."), "good", tr("Show"), lambda: subprocess.Popen(
                ["explorer", "/select,", os.path.normpath(path)]))

    def _restore(self):
        from . import backup
        path, _ = QFileDialog.getOpenFileName(self.window(), tr("Restore settings"), str(Path.home() / "Documents"),
                                              tr("Settings (*.json)"))
        if not path:
            return
        data, err = backup.read(path)
        if data is None:
            self.notify(tr("That file can't be used. {err}", err=err), "bad")
            return
        want = backup.changes(self.s, data)
        if want and not replay_guard.allowed(self, self.engine, self.s, want):
            return
        before = backup.restore(data, self.s, self.library, want)
        n = len(want)
        made = data.get("made", "")
        what = trn("{n} setting changed", "{n} settings changed", n) if n else tr("Your settings were the same already")
        self.notify(tr("Restored from the backup of {made}: {what}.", made=made, what=what) if made else
                    tr("Restored from the backup: {what}.", what=what), "good", tr("Undo"),
                    lambda: backup.undo(before, self.s, self.library))

    def _update_hook(self):
        from . import updates
        u = updates.updater
        if u is None:
            return
        u.changed = self._update_shown
        self._update_shown()

    def _update_shown(self):
        from . import updates
        u = updates.updater
        text = u.status if u is not None else ""
        self.update_status.setText(text)
        self.update_status.setVisible(bool(text))

    # ---------------------------------------------------------------- values in
    def load(self):
        self._loading = True
        s = self.s
        for key, w in self.ctl.items():
            v = s[key]
            if isinstance(w, ToggleSwitch):
                w.setChecked(bool(v))
            elif isinstance(w, QComboBox):
                w.setCurrentIndex(max(0, w.findData(v)))
            elif isinstance(w, Segmented):
                keys = [k for k, _ in w.items]
                w.set_current(keys.index(v) if v in keys else 0, animate=False)
            elif isinstance(w, KeyField):
                w.set_keys(v)
            elif isinstance(w, PadField):
                w.set_value(v)
            elif isinstance(w, QSpinBox):
                w.setValue(int(v or 0))
            elif isinstance(w, QLineEdit):
                w.setText(str(v or ""))
        self.self_switch.setChecked(not s["hide_from_capture"])
        self._key_backs()
        self._inputs_state()
        self._replay_show()
        self._auto_state()
        self._fill_screens()
        self._screens_state()
        self._hdr_text()
        self._fill_cams(quick=True)
        self._mic_text()
        self._fill_encoders()
        self._fill_devices()
        self._folder_text()
        self._quality_text()
        self._custom_state()
        self._advanced_state()
        self._replay_text()
        self._buffer_text()
        self.autostart.setChecked(autostart_on())
        self.min_row.setEnabled(self.autostart.isChecked())
        for sw in self.swatches:
            sw.setChecked(sw.key == s["accent"])
        self._about_text()
        self._loading = False

    def _fill_encoders(self):
        if not encoders.probed():
            self.encoder.clear()
            self.encoder.addItem(tr("Finding what this PC can use…"), "auto")
            self.encoder.setEnabled(False)
            QTimer.singleShot(500, self._fill_encoders)
            return
        self.encoder.setEnabled(True)
        best, _ = encoders.choose("auto", "h264")
        self.encoder.clear()
        self.encoder.addItem(tr("Automatic ({name})", name=best.name), "auto")
        model = self.encoder.model()
        for e in encoders.ENCODERS:
            self.encoder.addItem(e.name + ("" if e.works else tr(": not on this PC")), e.key)
            if not e.works:
                model.item(self.encoder.count() - 1).setEnabled(False)
        self.encoder.setCurrentIndex(max(0, self.encoder.findData(self.s["encoder"])))
        enc, codec = encoders.choose(self.s["encoder"], self.s["codec"])
        self.encoder_row.set_text(tr("Your graphics card makes the video, so games keep their speed.") if enc.gpu else
                                  tr("The processor makes the video. It works everywhere but takes time from games."))
        # formats the chosen encoder can make
        want = [enc] if self.s["encoder"] != "auto" else [e for e in encoders.ENCODERS if e.works]
        model = self.codec.model()
        for i in range(self.codec.count()):
            ok = any(self.codec.itemData(i) in e.works for e in want)
            model.item(i).setEnabled(ok)
        self.codec.setCurrentIndex(max(0, self.codec.findData(self.s["codec"])))
        failed = [e for e in encoders.ENCODERS if self.s["codec"] in e.failed]
        if codec == self.s["codec"]:
            note = CODEC_NOTES.get(codec, "")
        elif failed:
            note = tr("{name} couldn't make {get} just now, so {get2} is used until Hindsight is started again.",
                      name=failed[0].name, get=encoders.CODEC_NAMES.get(self.s["codec"]),
                      get2=encoders.CODEC_NAMES.get(codec))
        else:
            note = tr("{get} isn't possible with {name}; {get2} is used.", get=encoders.CODEC_NAMES.get(self.s['codec']), name=enc.name, get2=encoders.CODEC_NAMES.get(codec))
        self.codec_row.set_text(note)
        self.codec_row.set_error("")
        self._quality_text()                            # Lossless: whether this encoder can, now that it's known

    def _fill_screens(self):
        self.pip_main.blockSignals(True)
        self.pip_main.clear()
        for i, m in enumerate(sources.monitors()):
            self.pip_main.addItem(theme.icon("monitor"), m.label, i)
        self.pip_main.setCurrentIndex(max(0, self.pip_main.findData(int(self.s["pip_main"]))))
        self.pip_main.blockSignals(False)
        fps = self.ctl["fps"]
        fps.blockSignals(True)
        fps.clear()
        for v, t in fps_items(self.engine):
            fps.addItem(t, v)
        fps.setCurrentIndex(max(0, fps.findData(int(self.s["fps"] or 0))))
        fps.blockSignals(False)

    def _screens_state(self):
        pip = self.s["layout"] == "pip"
        for r in (self.swap_row, self.corner_row):
            r.setEnabled(pip)
        self.main_row.setEnabled(pip and not self.s["pip_swap"])
        on = self.s["source"] == "screens"
        n = len(sources.monitors())
        self.heads["screens"].findChildren(QLabel)[-1].setText(
            tr("Only one screen is connected now.") if n < 2 else
            tr("These are used now: Every screen is chosen on the Capture page.") if on else
            tr("Choose Every screen on the Capture page to record all your screens in one video."))

    def _hdr_text(self):
        states = sources.hdr_states().values()
        can = any(c for c, _ in states)
        on = any(o for _, o in states)
        self.hdr_row.setEnabled(can)
        self.hdr_row.set_text(
            tr("None of your screens can show HDR.") if not can else
            tr("When Windows shows the screen in HDR, it's recorded in HDR: 10-bit HEVC or AV1, for HDR screens and video "
            "sites. Off: in SDR, as most people see it. ") +
            (tr("HDR is on now.") if on else tr("HDR is off in Windows now (Settings › System › Display › HDR).")))

    def _fill_cams(self, quick: bool = False):
        """The cameras: listing them takes FFmpeg half a second, so it's done once, on a worker thread."""
        if quick and self._cams is not None:
            self._show_cams()
            return
        import threading

        def work():
            found = sources.webcams()
            QTimer.singleShot(0, self, lambda: (setattr(self, "_cams", found), self._show_cams()))
        threading.Thread(target=work, daemon=True).start()
        self._show_cams()

    def _show_cams(self):
        cur = self.s["webcam"] or ""
        names = list(self._cams or [])
        if cur and cur not in names:
            names.append(cur)
        self.cam.blockSignals(True)
        self.cam.clear()
        self.cam.addItem(tr("None"), "")
        for n in names:
            self.cam.addItem(n if (self._cams is None or n in self._cams) else tr("{n} (not found)", n=n), n)
        self.cam.setCurrentIndex(max(0, self.cam.findData(cur)))
        self.cam.blockSignals(False)
        self._card_state()
        for r in (self.cam_corner_row, self.cam_size_row, self.cam_shape_row, self.cam_zoom_row, self.cam_mirror_row,
                  self.cam_key_row, self.cam_sync_row):
            r.setEnabled(bool(cur))
        self._cam_state()
        self.cam_row.set_text(tr("Looking for cameras…") if self._cams is None else
                              tr("No camera was found.") if not self._cams else "")

    def _cam_moved(self, corner: str, x: float, y: float):
        if corner == "free":
            self.s.set("webcam_x", x)
            self.s.set("webcam_y", y)
        self._set("webcam_corner", corner)

    def _cam_state(self):
        """The camera's look shown: the place's picture, the background's words and the wall's button."""
        self.cam_place.read()
        key = self.s["webcam_key"]
        has_wall = camera.wall_path().is_file()
        self.cam_wall_btn.setVisible(key == "wall")
        if self._wall_count == 0:
            self.cam_wall_btn.setText(tr("Take the wall again") if has_wall else tr("Take the wall"))
        model = personkey.model_present()
        item = self.ctl["webcam_key"].model().item(self.ctl["webcam_key"].findData("person"))
        if item is not None:
            item.setEnabled(model or key == "person")
            item.setToolTip("" if model else tr("The person model isn't there (bin\\{MODEL}).", MODEL=personkey.MODEL))
        texts = {"off": tr("Its background taken out: a green screen behind you, a plain wall, or anything behind you "
                        "with a person model."),
                 "green": tr("The green behind you is taken out. Even light on the screen, without shadows, works best."),
                 "wall": (tr("Taken out where the picture is like the wall's picture. Take it again when the light or "
                          "the camera's framing changes.") if has_wall else
                          tr("First a picture of the wall: step out of the camera's view when it counts down.")),
                 "person": (tr("A person model on the graphics card finds you and takes out everything else. It takes a "
                            "little of the graphics card while capture runs; if you're shown late, move the camera's "
                            "timing earlier.") if model else
                            tr("The person model isn't there (bin\\{MODEL}), so the background stays.", MODEL=personkey.MODEL))}
        self.cam_key_row.set_text(texts.get(key, texts["off"]))

    def _take_wall(self):
        """A countdown to step out of the picture, then the camera's picture is taken (on a worker thread)."""
        if not (self.s["webcam"] or "") or self._wall_count:
            return
        self._wall_count = 3
        self.cam_wall_btn.setEnabled(False)
        self.cam_wall_btn.setText(tr("Step aside: 3"))
        self.cam_key_row.set_error("")
        self._wall_timer.start()

    def _wall_tick(self):
        self._wall_count -= 1
        if self._wall_count > 0:
            self.cam_wall_btn.setText(tr("Step aside: {wall_count}", wall_count=self._wall_count))
            return
        self._wall_timer.stop()
        self.cam_wall_btn.setText(tr("Taking it…"))
        import threading
        cam = self.s["webcam"]
        busy = bool(self.engine.session is not None and self.engine.session.cam)

        def work():
            err = camera.take_wall(cam, busy)
            QTimer.singleShot(0, self, lambda: self._wall_done(err))
        threading.Thread(target=work, daemon=True).start()

    def _wall_done(self, err: str):
        import time
        self._wall_count = 0
        self.cam_wall_btn.setEnabled(True)
        if err:
            self.cam_key_row.set_error(err, "warn")
        else:
            self.s.set("webcam_wall_at", time.time())      # capture starts again with it
        self._cam_state()

    def _mic_text(self):
        keys = hotkeys.tip(self.s, "hotkey_mute")
        self.mute_row.set_text(tr("Silence on the microphone's track while it's off; the track stays.") +
                               (tr(" Its key: {keys}.", keys=keys) if keys else ""))
        self.ptt_key.setEnabled(bool(self.s["ptt"]))
        if self.s["mic_gate_tested"]:
            self.gate_row.set_text(tr("Silence between words, so the room isn't heard. It opens at {number:.0f} dB, found by the microphone test.", number=float(self.s['mic_gate_db'])))
        else:
            self.gate_row.set_text(tr("Silence between words, so the room isn't heard. Test the microphone on the "
                                   "Microphone page first: the test finds where the room ends and your voice begins."))
        tone = set(self.s["mic_tone"] or [])
        for key, box in self.tone_boxes.items():
            box.blockSignals(True)
            box.setChecked(key in tone)
            box.blockSignals(False)

    def _tone_set(self):
        self._set("mic_tone", [k for k, b in self.tone_boxes.items() if b.isChecked()])

    def _fill_devices(self):
        for combo_, output, key in ((self.sys_dev, True, "system_device"), (self.mic_dev, False, "mic_device"),
                                    (self.mic2_dev, False, "mic2_device")):
            devs = audio.devices(output)
            combo_.blockSignals(True)
            combo_.clear()
            d = next((x for x in devs if x.default), None)
            if key == "mic2_device":
                combo_.addItem(tr("Choose a microphone"), "")
            else:
                combo_.addItem(tr("Default: {name}", name=d.name) if d else tr("Default"), "")
            for x in devs:
                combo_.addItem(x.name, x.id)
            combo_.setCurrentIndex(max(0, combo_.findData(self.s[key])))
            combo_.setToolTip(combo_.currentText())
            combo_.blockSignals(False)

    def _folder_text(self):
        f = self.s.output_folder()
        try:
            free = shutil.disk_usage(f).free / 1e9
            space = tr("  ·  {free:.0f} GB free", free=free) if free >= 10 else tr("  ·  {free:.1f} GB free", free=free)
        except OSError:
            space = ""
        self.folder_row.set_text(str(f) + space)
        self.default_folder.setVisible(bool(self.s["folder"]))

    def _advanced_state(self):
        """Settings › Video › Advanced encoding: shown or not, and what each choice gives."""
        s = self.s
        show = bool(s["settings_advanced_open"])
        for r in self.adv_rows:
            self.video_group.set_visible(r, show)
        self.adv_btn.setText(tr("Hide") if show else tr("Show"))
        self.adv_btn.setIcon(theme.icon("up" if show else "down"))
        adv = encoders.Advanced.of(s)
        quality = adv.rate == "quality"
        self.quality_row.setEnabled(quality)
        self.mbps_row.setEnabled(not quality)
        if quality:
            mb = self.engine.mb_a_minute()
            self.rate_row.set_text(tr("Constant quality: every frame as good as the Quality above, so a still screen takes "
                                   "little room.") + (tr(" Now about {mb:.0f} MB a minute.", mb=mb) if mb else ""))
            self.mbps_row.set_text(tr("For Bitrate and Steady bitrate."))
        else:
            self.rate_row.set_text(tr("Around the bitrate below, more for hard moments.") if adv.rate == "vbr" else
                                   tr("The bitrate below all the time: a still screen takes as much room as a game."))
            mb = adv.mb_a_minute() or 0
            self.mbps_row.set_text(tr("About {mb:.0f} MB a minute of picture, {value:.1f} GB an hour.", mb=mb, value=mb * 60 / 1000))
        try:
            enc, codec = encoders.choose(s["encoder"], s["codec"])
            name = encoders.speed_name(enc, codec, adv.speed)
            self.speed_row.set_text(tr("Slower makes a better picture for the same size, and can lose frames in heavy games. {name}: {name2}.", name=enc.name, name2=name))
        except Exception:                                   # noqa: BLE001 - the encoders aren't known yet
            self.speed_row.set_text(tr("Slower makes a better picture for the same size, and can lose frames in heavy games."))

    def _custom_size(self):
        w, h = self.custom_w.value() // 2 * 2, self.custom_h.value() // 2 * 2
        if f"{w}x{h}" != self.s["custom_size"]:
            self._set("custom_size", f"{w}x{h}")
        self._custom_state()

    def _custom_state(self):
        """Size › Custom: its width and height, shown only while it's the size chosen."""
        size = custom_size(self.s["custom_size"]) or (1600, 900)
        for b, v in ((self.custom_w, size[0]), (self.custom_h, size[1])):
            b.blockSignals(True)
            b.setValue(v)
            b.blockSignals(False)
        self.video_group.set_visible(self.custom_row, self.s["resolution"] == "custom")

    def _quality_text(self):
        q = self.s["quality"]
        if q == "lossless":
            enc, codec = encoders.choose(self.s["encoder"], self.s["codec"])
            c2, q2 = encoders.for_quality(enc, codec, q) if encoders.probed() else (codec, q)
            if q2 != "lossless":
                self.quality_row.set_text(tr("{name} can't record lossless, so it's Near lossless. Lossless takes an "
                                             "NVIDIA graphics card, or the processor (Encoder, above).", name=enc.name))
                return
            text = tr("Nothing is lost to compression, and every pixel keeps its own colour. Huge files: about 4 to 5 GB a minute of a game at 1080p "
                      "and 60 fps, so a fast SSD. Hindsight and VLC play them; many players, browsers and editors "
                      "don't. Saves for sharing are made small as usual.")
            if c2 != codec:
                text += " " + tr("{fmt} can't be lossless, so it's recorded as {fmt2}.",
                                 fmt=encoders.CODEC_NAMES.get(codec, codec), fmt2=encoders.CODEC_NAMES.get(c2, c2))
            self.quality_row.set_text(text)
            return
        self.quality_row.set_text({"standard": tr("Good for sharing; the smallest files."),
                                   "high": tr("Sharp in motion. The best choice for most."),
                                   "very_high": tr("Fine detail in fast games; files about half as big again as High."),
                                   "near_lossless": tr("Hard to tell from the screen itself. Very big files: for editing.")}.get(q, ""))

    def _replay_text(self):
        secs = int(self.s["replay_seconds"])
        # what the replay keeps on the disk, from the quality's usual bit rate at 1080p60 (the real figure varies)
        mbps = {"standard": 12, "high": 20, "very_high": 32, "near_lossless": 60, "lossless": 600}.get(self.s["quality"], 20)
        mb = secs * mbps / 8
        size = tr("{value:.1f} GB", value=mb / 1000) if mb >= 1000 else tr("{mb:.0f} MB", mb=mb)
        self.replay_len_row.set_text(tr("Uses about {size} of disk space while it's on (at 1080p, 60 fps).", size=size))

    def _about_text(self):
        from PySide6 import __version__ as pyside
        enc, codec = encoders.choose(self.s["encoder"], self.s["codec"])
        codec = encoders.for_quality(enc, codec, self.s["quality"])[0]
        self.about_row.set_text(tr("Videos made with {summary}. Made with FFmpeg, libmpv and Qt {pyside}. Nothing you record leaves your PC.", summary=encoders.summary(enc, codec), pyside=pyside))

    # ---------------------------------------------------------------- values out
    def _set(self, key: str, value):
        if self._loading:
            return
        if key == "system_audio_device":
            key, value = "system_device", self.sys_dev.itemData(value) or ""
        elif key == "mic_audio_device":
            key, value = "mic_device", self.mic_dev.itemData(value) or ""
        elif key == "mic2_audio_device":
            key, value = "mic2_device", self.mic2_dev.itemData(value) or ""
        if self.s[key] != value and not replay_guard.allowed(self, self.engine, self.s, {key: value}):
            QTimer.singleShot(0, self.load)             # declined: shown as it is
            return
        self.s.set(key, value)

    def _changed(self, key: str):
        """A setting changed (here or elsewhere): show it."""
        if self._loading:
            return
        self._loading = True
        w = self.ctl.get(key)
        v = self.s[key]
        if isinstance(w, ToggleSwitch):
            w.setChecked(bool(v))
        elif isinstance(w, QComboBox):
            w.setCurrentIndex(max(0, w.findData(v)))
        elif isinstance(w, Segmented):
            keys = [k for k, _ in w.items]
            w.set_current(keys.index(v) if v in keys else 0)
        elif isinstance(w, KeyField):
            w.set_keys(v)
        elif isinstance(w, QSpinBox):
            w.setValue(int(v or 0))
        elif isinstance(w, QLineEdit):
            w.setText(str(v or ""))
        if key in ("encoder", "codec"):
            self._advanced_state()
            self._fill_encoders()
            self._about_text()
            self._quality_text()
        elif key in ("system_device", "mic_device", "mic2_device"):
            self._fill_devices()
            self._sound_state()
        elif key in ("audio_lossless", "mic2"):
            self._sound_state()
        elif key in ("inputs_on", "inputs_live"):
            self._inputs_state()
        elif key in ("settings_advanced_open", "rate_control", "enc_mbps", "enc_speed"):
            self._advanced_state()
        elif key == "folder":
            self._folder_text()
        elif key in ("buffer_folder", "replay_memory", "replay_memory_gb"):
            self._buffer_text()
        elif key == "hide_from_capture":
            self.self_switch.setChecked(not v)
        elif key in ("cover_on", "cover_programs"):
            self._cover_state()
        elif key == "quality":
            self._quality_text()
            self._replay_text()
        elif key in ("resolution", "custom_size"):
            self._custom_state()
        elif key == "replay_seconds":
            self._replay_text()
            self._replay_show()
        elif key in ("layout", "pip_swap", "source"):
            self._screens_state()
            if key == "source":
                self._card_state()
        elif key in ("webcam",):
            self._show_cams()
        elif key in ("webcam_corner", "webcam_x", "webcam_y", "webcam_size", "webcam_shape", "webcam_border",
                     "webcam_key", "webcam_wall_at"):
            self._cam_state()
        elif key == "game_profiles":
            self.game_list.refresh()
        elif key in ("card_device", "card_mode", "card_audio", "card_sound"):
            if key == "card_device":
                self._card_modes = None                 # asked again for the new card
            self._card_state()
        elif key in ("ptt", "hotkey_mute", "mic_muted", "mic_gate_db", "mic_gate_tested", "mic_tone"):
            self._mic_text()
        elif isinstance(w, PadField):
            w.set_value(v)
        elif key == "accent":
            for sw in self.swatches:
                sw.setChecked(sw.key == v)
        elif key in self.key_rows:
            QTimer.singleShot(0, self._key_errors)     # after the window has registered the keys again
        elif key == "separate_tracks":
            self._tracks_state()
        elif key == "auto_clip":
            self._auto_state()
        self._loading = False

    def _key_changed(self, key: str, keys: str):
        """New keys for an action. Where another action has one of them in the way, it's taken from that one (which keeps
        any other keys it has), and a note says so, with Undo."""
        row = self.key_rows[key]
        row.set_error("")
        before = {key: self.s[key]}
        taken = []                                  # (action, keys taken from it, keys it keeps)
        if keys:
            mine = {hotkeys.parse(k) for k in hotkeys.split(keys)} - {None}
            for other in hotkeys.ACTIONS:
                if not hotkeys.clash(hotkeys.ACTION[key], other):
                    continue
                theirs = hotkeys.split(self.s[other.setting])
                lost = [k for k in theirs if hotkeys.parse(k) in mine]
                if lost:
                    keep = [k for k in theirs if hotkeys.parse(k) not in mine]
                    before[other.setting] = self.s[other.setting]
                    taken.append((other, lost, keep))
                    self.s.set(other.setting, ", ".join(keep))
        self.s.set(key, keys)
        QTimer.singleShot(0, self._key_errors)
        if taken:
            me = hotkeys.ACTION[key].title
            parts = [f"“{o.title}”" + (tr(", which keeps {show}", show=hotkeys.show(', '.join(keep))) if keep else tr(", which has no key now"))
                     for o, _, keep in taken]
            lost = sorted({k for _, ks, _ in taken for k in ks})
            self.notify(tr("{join} is now for “{me}”. Taken from {join2}.", join=' and '.join(lost), me=me, join2=' and '.join(parts)), "info", tr("Undo"),
                        lambda: self._keys_back(before))

    def _keys_back(self, before: dict):
        """Undo for keys taken from other actions: every one as it was."""
        for k, v in before.items():
            self.s.set(k, v)
        QTimer.singleShot(0, self._key_errors)

    def _key_default(self, a):
        self.ctl[a.setting].set_keys(a.default)
        self._key_changed(a.setting, a.default)
        self._key_backs()

    def _key_backs(self):
        for k, back in self.key_backs.items():
            back.setVisible(hotkeys.split(self.s[k]) != hotkeys.split(hotkeys.ACTION[k].default))

    def _key_errors(self):
        """Beside each key: another program has it, or (for keys that work everywhere) it takes the key from them."""
        self._key_backs()
        failed = set(self.keys_failed())
        for k, row in self.key_rows.items():
            mine = hotkeys.split(self.s[k])
            taken = [v for v in mine if v in failed]
            if taken:
                row.set_error(tr("Another program already uses {join}, so it won't work. Choose other keys.", join=' and '.join(taken)))
            elif hotkeys.ACTION[k].scope == hotkeys.EVERYWHERE and any(hotkeys.takes_over(v) for v in mine):
                v = next(v for v in mine if hotkeys.takes_over(v))
                row.set_error(tr("While Hindsight runs, {v} does this in every program, in place of what it usually does there.", v=v), "warn")
            else:
                row.set_error("")

    def _reset_keys(self):
        for a in hotkeys.ACTIONS:
            self.s.set(a.setting, a.default)
            self.ctl[a.setting].set_keys(a.default)
        self._key_errors()

    def _choose_folder(self):
        d = QFileDialog.getExistingDirectory(self, tr("Where Hindsight saves"), str(self.s.output_folder()))
        if not d:
            return
        try:
            test = os.path.join(d, ".eg-write-test")
            with open(test, "w") as f:
                f.write("")
            os.remove(test)
        except OSError:
            self.notify(tr("Hindsight can't save in that folder. Choose another one."), "bad")
            return
        self._set("folder", os.path.normpath(d))

    def _autostart(self, on: bool):
        if self._loading:
            return
        if not set_autostart(on):
            self.notify(tr("Windows didn't allow Hindsight to start with it."), "bad")
            self._loading = True
            self.autostart.setChecked(autostart_on())
            self._loading = False
        self.s.set("start_with_windows", self.autostart.isChecked())
        self.min_row.setEnabled(self.autostart.isChecked())

    # ---------------------------------------------------------------- searching
    def _sections_parts(self) -> dict[str, list[QWidget]]:
        """What each section has below its heading, in order (groups, the Keys section's headings and buttons)."""
        heads = {w: k for k, w in self.heads.items()}
        out: dict[str, list[QWidget]] = {}
        cur = None
        for i in range(self.col.count()):
            w = self.col.itemAt(i).widget()
            if w is None or w in (self._spacer, self.none_found):
                continue
            if w in heads:
                cur = heads[w]
                out[cur] = []
            elif cur is not None:
                out[cur].append(w)
        return out

    @staticmethod
    def _words_of(w: QWidget) -> str:
        """The text of a row: its name and line, and what its controls can be set to."""
        parts = []
        for lab in w.findChildren(QLabel):
            parts.append(lab.text())
        for c in w.findChildren(QComboBox):
            parts += [c.itemText(i) for i in range(c.count())]
        for seg in w.findChildren(Segmented):
            parts += [t for _, t in getattr(seg, "items", [])]
        for f in w.findChildren(QLineEdit):
            parts.append(f.text())
        for b in w.findChildren(QAbstractButton):
            parts += [b.text(), b.accessibleName()]
        return " ".join(parts).lower()

    def _filter(self, text: str):
        words = text.lower().split()
        found: set[int] = set()
        for i, (key, title, _) in enumerate(SECTIONS):
            head, parts = self.heads[key], self._parts.get(key, [])
            extra = SEARCH_WORDS.get(key, "")           # (not `words`: those are what was typed)
            whole = " ".join([title, self._words_of(head), extra, tr(extra) if extra else ""]).lower()
            everything = not words or all(w in whole for w in words)
            any_shown = everything
            above: list[QWidget] = []               # headings and notes over a group (the Keys section's): shown with it
            for w in parts:
                if isinstance(w, Group):
                    sub = " ".join(a.text() for a in above if isinstance(a, QLabel)).lower()
                    shown = {r for r in w.rows if everything or all(x in f"{whole} {sub} {self._words_of(r)}" for x in words)}
                    on = w.show_rows(shown)
                    w.setVisible(on)
                    for a in above:
                        a.setVisible(on)
                    any_shown = any_shown or on
                    above = []
                elif w.property("over_group"):
                    above.append(w)
                else:
                    w.setVisible(everything)        # buttons for the whole section
            head.setVisible(any_shown)
            if any_shown:
                found.add(i)
        self.none_found.setText(tr("Nothing in Settings matches “{strip}”.", strip=text.strip()) if words and not found else "")
        self.none_found.setVisible(bool(words) and not found)
        self.sections.set_found(found if words else None)
        if not words:
            self._advanced_state()                  # its rows stay folded away unless opened
            self._auto_state()
            self._custom_state()
        elif self.s["resolution"] != "custom":
            self.video_group.set_visible(self.custom_row, False)
        self.scroll.verticalScrollBar().setValue(0)
        QTimer.singleShot(0, self._fit_spacer)
        if found:
            self.sections.set_current(min(found), animate=False)

    def eventFilter(self, obj, e):
        if obj is self.search and e.type() == e.Type.KeyPress and e.key() == Qt.Key.Key_Escape and self.search.text():
            self.search.clear()
            return True
        return super().eventFilter(obj, e)

    # ---------------------------------------------------------------- moving around
    def show_section(self, key: str):
        i = next((j for j, (k, *_) in enumerate(SECTIONS) if k == key), 0)
        QTimer.singleShot(0, lambda: self.show_index(i, animate=False))

    def show_index(self, i: int, animate: bool = True):
        head = self.heads[SECTIONS[i][0]]
        bar = self.scroll.verticalScrollBar()
        self._fit_spacer()
        y = max(0, min(bar.maximum(), head.y() - 40))
        self.sections.set_current(i, animate)
        if animate and theme.animations_allowed():
            self._jumping = True
            self._jump.stop()
            self._jump.setDuration(theme.SLOW)
            self._jump.setStartValue(bar.value())
            self._jump.setEndValue(y)
            self._jump.start()
        else:
            bar.setValue(y)

    def _fit_spacer(self):
        last = self.heads[SECTIONS[-1][0]]
        need = self.scroll.viewport().height() - (self._spacer.y() - last.y()) - 40
        self._spacer.setFixedHeight(max(0, need))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        QTimer.singleShot(0, self._fit_spacer)

    def showEvent(self, e):
        super().showEvent(e)
        self._fill_devices()
        self._folder_text()
        self._buffer_text()
        self._key_errors()
        self._loading, was = True, self._loading            # switched in Task Manager meanwhile
        self.autostart.setChecked(autostart_on())
        self.min_row.setEnabled(self.autostart.isChecked())
        self._loading = was
        QTimer.singleShot(0, self._fit_spacer)

    def _follow(self, value: int):
        if self._jumping:
            return
        i = None
        for j, (k, *_) in enumerate(SECTIONS):
            if self.heads[k].isVisible() and self.heads[k].y() - 40 <= value + 60:
                i = j
        if i is None:
            i = next((j for j, (k, *_) in enumerate(SECTIONS) if self.heads[k].isVisible()), 0)
        self.sections.set_current(i)
