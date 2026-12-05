"""Settings: every choice in one place, in sections (video, sound, instant replay, keys, files, startup, appearance), each
a card of rows: what it is and what it does on the left, the control on the right. Changes apply at once; there is no
Save button. A list of the sections on the left jumps to them and follows the scrolling."""
from __future__ import annotations

import os
import shutil
import sys
import winreg

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QAbstractButton, QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from . import audio, camera, encoders, hotkeys, paths, personkey, replay_guard, sources
from . import eg_theme as theme
from .camplace import CamPlace
from .capture_page import LAYOUTS, QUALITY, REPLAY_LENGTHS, RESOLUTIONS, fps_items
from .chrome import BAND
from .widgets import DurationSpin, KeyField, PadField, Segmented, ToggleSwitch, button, hline

SECTIONS = [("video", "Video", "video"), ("screens", "Every screen", "screens"), ("camera", "Camera", "webcam"),
            ("card", "Capture card", "game"), ("sound", "Sound", "volume"), ("replay", "Instant replay", "replay"), ("keys", "Keys", "keyboard"),
            ("files", "Files", "folder"), ("startup", "Startup and messages", "home"), ("appearance", "Appearance", "palette"),
            ("about", "About", "info")]
CORNERS = [("tl", "Top left"), ("tr", "Top right"), ("bl", "Bottom left"), ("br", "Bottom right")]
CAM_PLACES = CORNERS + [("free", "Where you put it")]
CAM_SHAPES = [("as_is", "As the camera sees it"), ("rounded", "Rounded corners"), ("square", "Square"), ("round", "Round")]
CAM_BORDERS = [(0, "None"), (2, "Thin"), (4, "Medium"), (8, "Thick")]
CAM_ZOOMS = [(100, "Whole picture"), (125, "125 %"), (150, "150 %"), (200, "200 %")]
CAM_KEYS = [("off", "Kept"), ("green", "Green screen"), ("wall", "A plain wall"), ("person", "Anything behind you")]
STORAGE = [(0, "No limit"), (25, "25 GB"), (50, "50 GB"), (100, "100 GB"), (250, "250 GB"), (500, "500 GB"),
           (1000, "1 TB")]
AGES = [(0, "As long as there's room"), (7, "A week"), (30, "A month"), (90, "Three months"), (365, "A year")]
KEY_GROUPS = [(hotkeys.EVERYWHERE, "Everywhere, also in games"), (hotkeys.WINDOW, "Between pages"),
              (hotkeys.CLIPS, "On the Clips page"), (hotkeys.EDITOR, "In the clip editor")]
CODECS = [("h264", "H.264: plays everywhere"), ("hevc", "HEVC: smaller files, newer devices"),
          ("av1", "AV1: smallest files, newest devices")]
BITRATES = [(128, "128 kbps"), (160, "160 kbps"), (192, "192 kbps (recommended)"), (256, "256 kbps"), (320, "320 kbps")]
MIC_SIDES = [("auto", "Automatic: the side that has sound"), ("left", "Left"), ("right", "Right"), ("both", "Both, mixed")]
SLOTS = [(6, "Six at once"), (8, "Eight at once"), (12, "Twelve at once")]
RATES = [("quality", "Quality"), ("vbr", "Bitrate"), ("cbr", "Steady bitrate")]
MBPS = [(m, f"{m} Mbps") for m in (4, 6, 8, 10, 15, 20, 30, 40, 50, 80, 100)]
KEYS = [(0.5, "Twice a second"), (1.0, "Every second (recommended)"), (2.0, "Every 2 seconds")]
SPEED_ITEMS = [("auto", "Automatic (recommended)")] + [(n, f"{n}: {w}") for n, w in
                                                       ((1, "fastest"), (2, "faster"), (3, "fast"), (4, "balanced"),
                                                        (5, "better"), (6, "better still"), (7, "best quality"))]
BFRAMES = [("auto", "Automatic"), (0, "Off"), (1, "1"), (2, "2"), (3, "3"), (4, "4")]
VOLUMES = [(25, "25 %"), (50, "50 %"), (75, "75 %"), (100, "100 %")]
MEMORY = [(1, "Up to 1 GB"), (2, "Up to 2 GB"), (3, "Up to 3 GB"), (4, "Up to 4 GB")]
AFTER = [(0, "No"), (5, "5 seconds"), (10, "10 seconds"), (15, "15 seconds"), (30, "30 seconds")]
PLAY = [("off", "Off: as set above"), ("replay", "Instant replay while a game runs"), ("record", "Record each game")]
SPLIT = [("off", "One file"), ("30m", "A file every 30 minutes"), ("60m", "A file every hour"),
         ("4gb", "A file every 4 GB")]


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
SEARCH_WORDS = {"video": "fps frames resolution bitrate codec encoder nvenc amf quick sync h264 hevc av1 mp4 mkv quality advanced keyframe key frame gop cbr vbr preset b-frames lookahead look-ahead dropped tutorial clicks mouse keystrokes keyboard typing overlay",
                "screens": "monitors displays multiple dual two screens picture in picture",
                "camera": "webcam facecam face cam sync delay timing mirror flip zoom crop round circle border green screen chroma key background wall position move drag",
                "card": "console playstation ps5 xbox switch hdmi elgato cam link capture device external",
                "sound": "audio volume mixer microphone mic speakers headset tracks programs apps discord spotify game monitor hear sync delay offset latency timing flac lossless second guest",
                "replay": "buffer clip length minutes seconds drive disk restart start over ask per game profile profiles each game", "keys": "hotkeys shortcuts keybinds bindings "
                "bind rebind controller gamepad xbox", "files": "folder storage disk drive space location save path",
                "startup": "start windows tray notifications chime boot", "appearance": "theme dark light colour color accent",
                "about": "version update log crash problem report bug github"}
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
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, autostart_command())
            else:
                try:
                    winreg.DeleteValue(k, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def autostart_on() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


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
        self.text.setVisible(bool(text))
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
            wl.setContentsMargins(16, 0, 16, 0)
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
        self.setAccessibleName(f"{name} accent")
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
        self.setAccessibleName("Settings sections")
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
    c = QComboBox()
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
        sl.addWidget(theme.label("Settings", "Title"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search settings")
        self.search.setAccessibleName("Search settings")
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

    def _segmented(self, key: str, items, width: int = 0) -> Segmented:
        seg = Segmented([t for _, t in items])
        if width:
            seg.setFixedWidth(width)
        seg.changed.connect(lambda i: self._set(key, items[i][0]))
        seg.items = items
        self.ctl[key] = seg
        return seg

    def _video(self):
        g = self._section("video", "Video", "Applies to instant replay at once, and to recordings started after the change.")
        self.encoder = combo([], 280)
        self.encoder.activated.connect(lambda i: self._set("encoder", self.encoder.itemData(i)))
        self.encoder_row = g.add(Row("Encoder", "", self.encoder, "lightning"))
        self.codec = combo(CODECS, 280)
        self.codec.activated.connect(lambda i: self._set("codec", self.codec.itemData(i)))
        self.codec_row = g.add(Row("Video format", "", self.codec, "film"))
        self.quality_row = g.add(Row("Quality", "", self._segmented("quality", QUALITY, 400), "gauge"))
        self.fps_row = g.add(Row("Frame rate", "Frames each second. 60 is smooth for games; 30 makes smaller files. Native "
                                 "follows the screen's refresh rate, up to 240 (Windows' screen capture gives no more).",
                                 self._combo("fps", fps_items(self.engine), 200), "stopwatch"))
        g.add(Row("Variable frame rate", "A frame only when the picture changes, so a still screen takes almost no room. "
                  "The frame rate above becomes the most there can be. Players are fine with it; some video editors "
                  "aren't.", self._toggle("vfr", "Variable frame rate"), "speed"))
        self.hdr_row = g.add(Row("Keep HDR", "", self._toggle("hdr", "Keep HDR"), "hdr"))
        g.add(Row("Size", "Native keeps every pixel of the screen. A smaller size makes smaller files.",
                  self._combo("resolution", [(k, "Native" if k == "native" else t) for k, t in RESOLUTIONS], 160), "fit"))
        g.add(Row("Show the mouse pointer", "", self._toggle("cursor", "Show the mouse pointer"), "select"))
        g.add(Row("Show clicks", "For tutorials: a ring where you click, a colour for each button. In recordings of a "
                  "screen or a part of one, and on your screen while capture runs.",
                  self._toggle("show_clicks", "Show clicks"), "hand"))
        self.keys_row = g.add(Row("Show keys", "The keys you press, in a corner. Everything typed is shown, passwords "
                                  "too: turn it off before typing one.", None, "keyboard"))
        self.keys_row.add(self._combo("keys_corner", CORNERS, 150))
        self.ctl["keys_corner"].setAccessibleName("Corner for the keys")
        self.keys_row.add(self._toggle("show_keys", "Show keys"))
        g.add(Row("Leave out overlays", "While a game fills the screen, only the game's own window is recorded, so overlay "
                  "windows, notifications and other programs on top of it are left out. Overlays a game draws into its "
                  "own picture, like Steam's, can only be turned off in their own settings. Instant replay starts again "
                  "when a game starts or closes.", self._toggle("game_only", "Leave out overlays"), "layers"))
        self.self_switch = ToggleSwitch(name="Record Hindsight's windows")
        self.self_switch.toggled.connect(lambda on: self._set("hide_from_capture", not on))
        g.add(Row("Record Hindsight's windows", "Off: its window and the preview are left out of recordings, clips and "
                  "screenshots, and of other programs' captures such as screen sharing. On: it's recorded like any other "
                  "window, and can be chosen as the window to capture. Picture in picture is always left out.",
                  self.self_switch, "eye"))
        g.add(Row("Preview on the Capture page", "A live picture of what's captured. It only runs while you can see it.",
                  self._toggle("preview", "Preview on the Capture page"), "eye"))
        g.add(Row("Preview smoothness", "How far the preview and picture in picture are behind the screen. Faster uses a "
                  "little more of the processor, only while a preview is showing.",
                  self._combo("preview_fps", [(120, "120 fps: 25 ms behind"), (60, "60 fps: 50 ms behind"),
                                              (30, "30 fps: 85 ms behind")], 200), "stopwatch"))
        g.add(Row("File type", "MP4 plays everywhere. MKV can still be opened if the PC turns off during a recording.",
                  self._segmented("container", [("mp4", "MP4"), ("mkv", "MKV")], 160), "video"))
        self.adv_row = g.add(Row("Advanced encoding", "How the picture is measured out, how often a key picture comes, and "
                                 "speed against quality. The defaults suit most.", None, "settings"))
        self.adv_btn = button("Show", "ghost", "down")
        self.adv_btn.clicked.connect(lambda: self._set("settings_advanced_open", not self.s["settings_advanced_open"]))
        self.adv_row.add(self.adv_btn)
        self.rate_row = g.add(Row("How it's measured", "", self._segmented("rate_control", RATES, 360), "gauge"))
        self.mbps_row = g.add(Row("Bitrate", "", self._combo("enc_mbps", MBPS, 160), "wave"))
        g.add(Row("Key pictures", "Clips and Same quality saves start at one. More often: cuts land closer. Further "
                  "apart: a little smaller files.", self._combo("keyframe_s", KEYS, 240), "flag"))
        self.speed_row = g.add(Row("Speed against quality", "", self._combo("enc_speed", SPEED_ITEMS, 240), "speed"))
        g.add(Row("B-frames", "Pictures made from the ones before and after: smaller files at the same quality, a little "
                  "more work for the encoder. H.264 and HEVC only.", self._combo("enc_bframes", BFRAMES, 160), "layers"))
        g.add(Row("Look-ahead", "The encoder looks 20 frames ahead to spend the bits better. It takes more of the "
                  "graphics card's memory.", self._toggle("enc_lookahead", "Look-ahead"), "eye"))
        self.video_group = g
        self.adv_rows = g.rows_after(self.adv_row)

    def _screens(self):
        g = self._section("screens", "Every screen at once", "Choose Every screen on the Capture page to record all your "
                                                             "screens in one video.")
        g.add(Row("Layout", "", self._combo("layout", LAYOUTS, 240), "grid"))
        self.swap_row = g.add(Row("Picture in picture follows you", "The screen with the window you're using is the big "
                                  "one; the other moves to the corner. Off: the big screen stays the one chosen below.",
                                  self._toggle("pip_swap", "Picture in picture follows you"), "pip"))
        self.pip_main = combo([], 330)
        self.pip_main.activated.connect(lambda i: self._set("pip_main", self.pip_main.itemData(i)))
        self.ctl["pip_main"] = self.pip_main
        self.main_row = g.add(Row("The big screen", "", self.pip_main, "monitor"))
        self.corner_row = g.add(Row("The small screen's corner", "", self._combo("pip_corner", CORNERS, 160), "pip"))

    def _camera(self):
        g = self._section("camera", "Camera", "Your webcam on recordings and clips. It's put in by the processor, which "
                                              "takes a little more of it while it's on.")
        self.cam = combo([("", "None")], 300)
        self.cam.activated.connect(lambda i: self._set("webcam", self.cam.itemData(i) or ""))
        self.cam_row = g.add(Row("Camera", "", self.cam, "webcam"))
        look = theme.icon_button("refresh", "Look for cameras again")
        look.clicked.connect(self._fill_cams)
        self.cam_row.add(look)
        self.cam_corner_row = g.add(Row("Place", "Drag it anywhere on the picture, or choose a corner. Arrow keys "
                                        "move it too.", None, "pip"))
        self.cam_place = CamPlace(self.s)
        self.cam_place.moved.connect(self._cam_moved)
        self.cam_corner_row.add(self.cam_place)
        self.cam_corner_row.align_top()
        self.cam_corner_row.add(self._combo("webcam_corner", CAM_PLACES, 170))
        self.cam_size_row = g.add(Row("Size", "Its height, against the picture's.",
                                      self._combo("webcam_size", [(15, "Small: 15 %"), (25, "Medium: 25 %"),
                                                                  (35, "Large: 35 %")], 170), "fit"))
        self.cam_shape_row = g.add(Row("Shape", "Its frame, and a white border around it.",
                                       self._combo("webcam_shape", CAM_SHAPES, 210), "select"))
        self.cam_shape_row.add(self._combo("webcam_border", CAM_BORDERS, 110))
        self.ctl["webcam_border"].setAccessibleName("Border")
        self.ctl["webcam_border"].setToolTip("A white border around it")
        self.cam_zoom_row = g.add(Row("Zoom", "Closer in on you: the middle of the camera's picture, made larger.",
                                      self._combo("webcam_zoom", CAM_ZOOMS, 170), "zoom_in"))
        self.cam_mirror_row = g.add(Row("Mirror", "Left and right swapped, as in a mirror.", None, "replace"))
        self.cam_mirror_row.add(self._toggle("webcam_mirror", "Mirror the camera"))
        self.cam_key_row = g.add(Row("Background", "", self._combo("webcam_key", CAM_KEYS, 170), "eyedropper"))
        self.cam_wall_btn = button("Take the wall")
        self.cam_wall_btn.setToolTip("A picture of the wall behind you, with you out of it")
        self.cam_wall_btn.clicked.connect(self._take_wall)
        self.cam_key_row.add(self.cam_wall_btn)
        self._wall_count = 0
        self._wall_timer = QTimer(self, interval=1000, timeout=self._wall_tick)
        self.cam_sync_row = g.add(Row("Timing", "Most cameras show you a little late. If your lips move after your "
                                      "voice, move the camera earlier (minus); clap in front of it to check.",
                                      self._ms("sync_cam_ms", "Camera timing"), "clock"))
        self._cams: list[str] | None = None

    def _card(self):
        g = self._section("card", "Capture card", "A console or another device through a capture card: chosen on the "
                                                  "Capture page, under What's captured.")
        self.card_dev = combo([("", "None")], 300)
        self.card_dev.activated.connect(self._card_pick)
        self.card_row = g.add(Row("Capture card", "", self.card_dev, "game"))
        look = theme.icon_button("refresh", "Look for capture cards again")
        look.clicked.connect(lambda: self._fill_cams())
        self.card_row.add(look)
        self.card_mode = combo([], 300)
        self.card_mode.activated.connect(lambda i: self._set("card_mode", self.card_mode.itemData(i) or ""))
        self.card_mode_row = g.add(Row("Picture", "What the card sends. The most frames a second first; JPEG takes the "
                                                  "processor more to unpack.", self.card_mode, "video"))
        self.card_audio = combo([], 300)
        self.card_audio.activated.connect(lambda i: self._set("card_audio", self.card_audio.itemData(i) or ""))
        self.card_sound_row = g.add(Row("Sound", "The recording device its sound comes in on, on a track of its own "
                                                 "and in the mix.", self.card_audio, "volume"))
        self.card_sound_row.add(self._toggle("card_sound", "Record the capture card's sound"))
        self.card_vol_row = g.add(Row("Its volume", "In recordings and clips.",
                                      self._combo("card_volume", VOLUMES, 120), "volume"))
        self.card_hear_row = g.add(Row("Hear it on this PC", "On Windows' default output, a moment late. It's left out "
                                                            "of PC sound, so it isn't recorded twice.", None,
                                       "headphones"))
        self.card_hear_row.add(self._toggle("card_monitor", "Hear the capture card on this PC"))
        self.card_sync_row = g.add(Row("Timing", "If its sound comes before the picture, move it later (plus).",
                                       self._ms("sync_card_ms", "Capture card's sound timing"), "clock"))
        self._card_modes: list | None = None

    def _card_pick(self, i: int):
        name = self.card_dev.itemData(i) or ""
        if not name:
            self._set("card_device", "")
            return
        from . import card
        self.card_dev.setEnabled(False)
        self.card_row.set_text("Getting the capture card ready…")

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
        self.card_dev.addItem("None", "")
        for n in names:
            self.card_dev.addItem(n if (self._cams is None or n in self._cams) else f"{n} (not found)", n)
        self.card_dev.setCurrentIndex(max(0, self.card_dev.findData(cur)))
        self.card_dev.blockSignals(False)
        captured = self.s["source"] == "card"
        self.card_row.set_text("" if not cur else "Captured now." if captured else
                               "Not captured now: choose Capture card on the Capture page.")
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
        self.card_mode.addItem("As the card gives it", "")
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
        self.card_audio.addItem("Choose its sound", "")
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
        g = self._section("sound", "Sound")
        self.sys_dev = QComboBox()
        self.sys_dev.setFixedWidth(300)
        self.sys_dev.activated.connect(lambda i: self._set("system_audio_device", i))
        r = g.add(Row("PC sound", "Games, calls and everything else the PC plays.", None, "volume"))
        r.add(self.sys_dev)
        r.add(self._toggle("system_audio", "Record PC sound"))
        self.mic_dev = QComboBox()
        self.mic_dev.setFixedWidth(300)
        self.mic_dev.activated.connect(lambda i: self._set("mic_audio_device", i))
        r = g.add(Row("Microphone", "Your voice. Test it on the Microphone page.", None, "mic"))
        r.add(self.mic_dev)
        r.add(self._toggle("mic", "Record the microphone"))
        g.add(Row("Microphone side", "Many USB microphones send sound on one side only. Automatic finds it.",
                  self._combo("mic_channel", MIC_SIDES), "headphones"))
        self.mic2_dev = QComboBox()
        self.mic2_dev.setFixedWidth(300)
        self.mic2_dev.activated.connect(lambda i: self._set("mic2_audio_device", i))
        r = g.add(Row("Second microphone", "A guest's, or a second headset: on a track of its own, and in the mix.",
                      None, "mic"))
        r.add(self.mic2_dev)
        self.mic2_switch = self._toggle("mic2", "Record the second microphone")
        r.add(self.mic2_switch)
        self.monitor_row = g.add(Row("Hear my microphone", "While Hindsight captures, your microphone plays on Windows' "
                                     "default output a moment late, as it's recorded. Use headphones, or the speakers "
                                     "echo into it. Hindsight's own sound is left out of PC sound then, so your voice "
                                     "isn't in it twice.", None, "headphones"))
        self.monitor_row.add(self._combo("mic_monitor_volume", VOLUMES, 100))
        self.monitor_row.add(self._toggle("mic_monitor", "Hear my microphone"))
        r = g.add(Row("Timing", "If a sound is heard before or after the picture, move it: plus is later, minus "
                      "earlier. The game's and programs' tracks go with PC sound.", None, "clock"))
        for key, name in (("sync_system_ms", "PC sound"), ("sync_mic_ms", "Microphone"), ("sync_mic2_ms", "Mic 2")):
            lab = theme.label(name, "Caption", "dim")
            r.add(lab)
            spin = self._ms(key, f"{name} timing")
            spin.setFixedWidth(96)
            r.add(spin)
            if key == "sync_mic2_ms":
                self.mic2_sync = (lab, spin)
        g.add(Row("Take background noise out", "Light takes steady hiss out. Strong takes fans, keyboards and hum out "
                  "too, with a model trained on voices (a little more work for the processor).",
                  self._combo("mic_noise", [("off", "Leave it in"), ("light", "Light"), ("strong", "Strong")], 160),
                  "equalizer"))
        self.gate_row = g.add(Row("Noise gate", "", self._toggle("mic_gate", "Noise gate"), "mic"))
        g.add(Row("Even out my voice", "Quiet words louder, loud ones not clipped.",
                  self._toggle("mic_even", "Even out my voice"), "wave"))
        self.tone_row = g.add(Row("Voice tone", "Less rumble cuts desk knocks and hum. Clearer adds a little presence. "
                                  "Softer s turns sharp s and sh sounds down.", None, "equalizer"))
        self.tone_boxes = {}
        for key, name in (("rumble", "Less rumble"), ("clear", "Clearer"), ("deess", "Softer s")):
            box = QCheckBox(name)
            box.toggled.connect(lambda _on: self._tone_set())
            self.tone_boxes[key] = box
            self.tone_row.add(box)
        g.add(Row("Lower the game while you talk", "In the track with PC sound and the microphone together, PC sound "
                  "goes down while you're heard. The tracks of their own stay as they were.",
                  self._toggle("duck", "Lower the game while you talk"), "volume"))
        self.mute_row = g.add(Row("Microphone off", "", self._toggle("mic_muted", "Microphone off"), "mic_off"))
        self.ptt_row = g.add(Row("Push to talk", "The microphone is heard only while you hold a key or a mouse side "
                                 "button, and a quarter of a second after you let go.", None, "mic"))
        self.ptt_key = KeyField(mouse=True)
        self.ptt_key.setFixedWidth(184)
        self.ptt_key.keysChanged.connect(lambda v: self._set("ptt_key", v))
        self.ptt_key.listening.connect(self.listening)
        self.ctl["ptt_key"] = self.ptt_key
        self.ptt_row.add(self.ptt_key)
        self.ptt_row.add(self._toggle("ptt", "Push to talk"))
        g.add(Row("Separate sound tracks", "Saves the mix, PC sound and microphone as tracks of their own, so you can "
                  "change the balance later. Players play the mix.", self._toggle("separate_tracks", "Separate sound tracks"),
                  "layers"))
        self.game_row = g.add(Row("The game on its own track", "The program you play: the one in full screen, or in front "
                                  "and playing sound. When you capture a window, that window's program.",
                                  self._toggle("game_track", "The game on its own track"), "game"))
        self.programs_row = g.add(Row("Each program on its own track", "", None, "apps"))
        self.slots_combo = self._combo("program_slots", SLOTS, 150)
        self.programs_row.add(self.slots_combo)
        self.programs_row.add(self._toggle("program_tracks", "Each program on its own track"))
        self._tracks_state()
        self.bitrate_row = g.add(Row("Sound quality", "AAC, as games and video sites use it.",
                                     self._combo("audio_bitrate", BITRATES), "wave"))
        g.add(Row("Lossless sound", "FLAC: the sound exactly as captured, about five times larger. Some players and "
                  "sites can't play it; saving a part to share makes AAC of it again.",
                  self._toggle("audio_lossless", "Lossless sound"), "wave"))
        self._sound_state()

    # ---------------------------------------------------------------- tracks of their own
    def _tracks_state(self):
        on = bool(self.s["separate_tracks"])
        for w in (self.game_row, self.programs_row):
            w.setEnabled(on)
        self.programs_row.set_text(
            "Every program under PC sound on the Capture page (found there, or added), as many at a time as chosen. "
            "In the clip editor each can be heard on its own, turned down or left out. PC sound still has everything."
            if on else "Turn on separate sound tracks first.")

    def _sound_state(self):
        """What depends on other sound settings: the bitrate (not for lossless), the second microphone's switch and
        timing (a microphone chosen, and on)."""
        self.bitrate_row.setEnabled(not self.s["audio_lossless"])
        has = bool(self.s["mic2_device"])
        self.mic2_switch.setEnabled(has)
        for w in self.mic2_sync:
            w.setEnabled(has and bool(self.s["mic2"]))

    def _replay(self):
        g = self._section("replay", "Instant replay", "While it's on, the last minutes are kept on the disk and replaced as "
                                                      "time goes on. Nothing is saved until you save a clip.")
        g.add(Row("Turn on when Hindsight starts", "", self._toggle("replay_on_start", "Turn on instant replay at start"),
                  "replay"))
        self.replay_len = combo(REPLAY_LENGTHS + [(-1, "Custom…")], 160)
        self.replay_len.setAccessibleName("Keep the last")
        self.replay_len.activated.connect(self._replay_pick)
        self.replay_custom = DurationSpin()
        self.replay_custom.setAccessibleName("Custom length, in minutes and seconds")
        self.replay_custom.setToolTip("Minutes and seconds (2:30), or hours (1:00:00)")
        self.replay_custom.valueChanged.connect(lambda v: self._set("replay_seconds", int(v)))
        keep = self.replay_custom.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self.replay_custom.setSizePolicy(keep)
        self.replay_len_row = g.add(Row("Keep the last", "", None, "clock"))
        self.replay_len_row.add(self.replay_custom)
        self.replay_len_row.add(self.replay_len)
        g.add(Row("Keep what happens next", "A clip goes on this long after you press its key, then it's saved.",
                  self._combo("save_after_s", AFTER, 160), "stopwatch"))
        g.add(Row("Only while you play", "A game is a program that fills the screen in front, or one you add below. "
                  "Instant replay stops a minute after the game closes; a recording stops when it does.",
                  self._combo("play_mode", PLAY, 280), "game"))
        g.add(Row("Count as games", "Programs that count even in a window. Their file names, with commas between.",
                  self._text("games_add", "Count as games", "game.exe, another.exe"), "game"))
        g.add(Row("Never count as games", "Programs that fill the screen but aren't games. Browsers and video players "
                  "never count.", self._text("games_skip", "Never count as games", "app.exe"), "eye_off"))
        self.games_row = g.add(Row("Settings for each game", "A frame rate, quality or size of its own, used while the "
                                   "game runs. Capture starts again with them when it starts and closes (a recording "
                                   "takes them when it ends).", None, "game"))
        add = button("Add a game…", icon="add")
        add.setAccessibleName("Add a game with settings of its own")
        self.games_row.add(add)
        from .gameprofiles import GameList
        self.game_list = GameList(self.s)
        add.clicked.connect(lambda: self.game_list.add_menu(add))
        g.lay.addWidget(self.game_list)
        g.extra[self.games_row] = self.game_list
        g.add(Row("Ask before it starts over", "Most changes keep what instant replay holds. A new size, frame rate, "
                  "quality, encoder or sound tracks can't be joined to it, so the replay starts over and lets it go: "
                  "you're asked first, with a way to save it as a clip.",
                  self._toggle("ask_replay_restart", "Ask before instant replay starts over"), "warning"))
        self.memory_row = g.add(Row("Keep it in memory", "", None, "drive"))
        self.memory_row.add(self._combo("replay_memory_gb", MEMORY, 150))
        self.memory_row.add(self._toggle("replay_memory", "Keep instant replay in memory"))
        self.buffer_row = g.add(Row("Kept on", "", None, "drive"))
        self.default_buffer = button("Use the usual place", "ghost")
        self.default_buffer.clicked.connect(lambda: self._set("buffer_folder", ""))
        self.buffer_row.add(self.default_buffer)
        change = button("Change…")
        change.setAccessibleName("Change where instant replay is kept")
        change.clicked.connect(self._choose_buffer)
        self.buffer_row.add(change)

    def _buffer_text(self):
        root = self.engine.buffer_root()
        try:
            free = shutil.disk_usage(root.anchor or root).free / 1e9
            space = f"  ·  {free:.0f} GB free" if free >= 10 else f"  ·  {free:.1f} GB free"
        except OSError:
            space = ""
        mem = bool(self.s["replay_memory"])
        self.buffer_row.set_text(f"{root}{space}\n" + (
            "Kept in memory instead (above). Only AV1, HDR and lossless sound are written here." if mem else
            "While instant replay is on, it's written here all the time. A fast drive with room to spare is best: on a "
            "slow one, saving a clip can hold up the whole PC."))
        self.default_buffer.setVisible(bool(self.s["buffer_folder"]))
        used = self.engine.mem_used() / 1024 ** 3
        self.memory_row.set_text("Instead of the disk, for people who mind wear on an SSD: nothing is written until you "
                                 "save a clip. It takes that much memory while it's on; a long replay at a high quality "
                                 "may keep less than its length. H.264 and HEVC." +
                                 (f" Now {used:.1f} GB." if mem and used > 0.05 else ""))

    def _choose_buffer(self):
        start = self.s["buffer_folder"] or str(self.engine.buffer_root())
        d = QFileDialog.getExistingDirectory(self, "Where instant replay is kept", start)
        if not d:
            return
        try:
            test = os.path.join(d, ".eg-write-test")
            with open(test, "w") as f:
                f.write("")
            os.remove(test)
        except OSError:
            self.notify("Hindsight can't write in that folder. Choose another one.", "bad")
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
        self._section("keys", "Keys", "Click one, then press the new keys: any key, alone or with Ctrl, Alt, Shift or Win. "
                                      "Keys another action has are moved to this one. Esc leaves it as it was; × turns "
                                      "it off.", group=False)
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
                usual = f"Use the usual keys: {hotkeys.show(a.default)}" if a.default else "Use the usual: none"
                back = theme.icon_button("refresh", usual)
                back.setAccessibleName(f"Use the usual keys for {a.title.lower()}")
                back.setCursor(Qt.CursorShape.PointingHandCursor)
                back.clicked.connect(lambda _=False, a=a: self._key_default(a))
                keep = back.sizePolicy()
                keep.setRetainSizeWhenHidden(True)
                back.setSizePolicy(keep)
                self.key_backs[a.setting] = row.add(back)
        reset = button("Use the usual keys", "ghost", "refresh")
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
        sub = theme.label("Controller", "Strong")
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

    def _pad_text(self):
        state = ("A controller is connected." if self.pads.any_connected else
                 "No controller is connected now." if self.pads.dll is not None else
                 "Windows' controller support (XInput) isn't on this PC.")
        self.pad_note.setText("Xbox controllers and others that work like one. Click a field, then press buttons together "
                              "on the controller: hold View with another button, so the game doesn't act on it too. "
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
            self.notify(f"{value} is now for “{hotkeys.ACTION[key[4:]].title}”. Taken from {names}, which has no buttons "
                        "now.", "info", "Undo", lambda: [self.s.set(k, v) for k, v in before.items()])

    def _files(self):
        g = self._section("files", "Files")
        self.folder_row = g.add(Row("Save in", "", None, "folder"))
        change = button("Change…")
        change.clicked.connect(self._choose_folder)
        show = button("Open", None, "folder_open")
        show.clicked.connect(lambda: os.startfile(str(self.s.output_folder())))
        self.folder_row.add(show)
        self.folder_row.add(change)
        self.default_folder = button("Use Videos", "ghost")
        self.default_folder.clicked.connect(lambda: self._set("folder", ""))
        self.folder_row.add(self.default_folder)
        g.add(Row("Inside it", "Clips, Recordings, Screenshots, Microphone and Exports each have their own folder.",
                  None, "grid"))
        self.storage_row = g.add(Row("Keep clips and recordings under", "When there's more, the oldest go to the Recycle "
                                     "Bin. Starred ones always stay.", self._combo("storage_gb", STORAGE, 200), "drive"))
        g.add(Row("Keep them for", "Older ones go to the Recycle Bin. Starred ones always stay.",
                  self._combo("storage_days", AGES, 200), "clock"))
        g.add(Row("Long recordings", "In parts, one recording is many files: a fault can't take hours with it, and each "
                  "is easier to send. Nothing is lost or doubled between them.", self._combo("split", SPLIT, 240), "video"))

    def _startup(self):
        g = self._section("startup", "Startup and messages")
        self.autostart_row = g.add(Row("Start with Windows", "Hindsight waits in the tray, so instant replay is ready "
                                       "when you play.", None, "home"))
        self.autostart = ToggleSwitch(name="Start with Windows")
        self.autostart.toggled.connect(self._autostart)
        self.autostart_row.add(self.autostart)
        self.min_row = g.add(Row("Start in the tray", "No window when it starts with Windows.",
                                 self._toggle("start_minimized", "Start in the tray"), "eye_off"))
        g.add(Row("Keep running when the window is closed", "Closing the window leaves Hindsight in the tray, with its "
                  "keys working. Quit from the tray's menu.", self._toggle("close_to_tray", "Keep running in the tray"), "pin"))
        g.add(Row("Show a message on the screen", "A small note in the corner when a clip, recording or screenshot is "
                  "saved. It doesn't take the keyboard or the mouse from your game.",
                  self._toggle("notify_overlay", "Show a message on the screen"), "info"))
        g.add(Row("Play a sound", "A short, quiet chime when something is saved.",
                  self._toggle("notify_sound", "Play a sound"), "volume"))

    def _appearance(self):
        g = self._section("appearance", "Appearance")
        g.add(Row("Theme", "", self._segmented("theme", list(theme.THEMES.items()), 380), "palette"))
        r = g.add(Row("Accent colour", "Buttons, the recording light and what's chosen.", None, "palette"))
        self.swatches: list[Swatch] = []
        for key, (name, colour) in theme.ACCENTS.items():
            sw = Swatch(key, name, colour)
            sw.clicked.connect(lambda _=False, k=key: self._set("accent", k))
            self.swatches.append(sw)
            r.add(sw)

    def _about(self):
        g = self._section("about", "About")
        self.about_row = g.add(Row(f"Hindsight {VERSION}", "", None, "info"))
        data = button("Open the settings folder", "ghost", "folder_open")
        data.clicked.connect(lambda: os.startfile(str(paths.data_dir())))
        self.about_row.add(data)
        from . import crashlog, updates
        self.problems_row = g.add(Row("When something goes wrong", "Hindsight writes what happened in a log on this "
                                      "PC; nothing is sent. Attach it when you report a problem.", None, "help"))
        logs = button("Open the log folder", "ghost", "folder_open")
        logs.clicked.connect(lambda: os.startfile(str(crashlog.folder())))
        self.problems_row.add(logs)
        report = button("Report a problem", "ghost", "link")
        report.setToolTip(updates.ISSUES)
        report.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(updates.ISSUES)))
        self.problems_row.add(report)
        if updates.URL:
            self.update_row = g.add(Row("Look for updates", "Once a day Hindsight asks whether there's a newer version. "
                                        "Only that question leaves your PC.",
                                        self._toggle("update_check", "Look for updates"), "update"))
            now = button("Look now", "ghost")
            now.clicked.connect(lambda: updates.check(self.notify, quiet=False))
            self.update_row.add(now)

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
        self._replay_show()
        self._fill_screens()
        self._screens_state()
        self._hdr_text()
        self._fill_cams(quick=True)
        self._mic_text()
        self._fill_encoders()
        self._fill_devices()
        self._folder_text()
        self._quality_text()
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
            self.encoder.addItem("Finding what this PC can use…", "auto")
            self.encoder.setEnabled(False)
            QTimer.singleShot(500, self._fill_encoders)
            return
        self.encoder.setEnabled(True)
        best, _ = encoders.choose("auto", "h264")
        self.encoder.clear()
        self.encoder.addItem(f"Automatic ({best.name})", "auto")
        model = self.encoder.model()
        for e in encoders.ENCODERS:
            self.encoder.addItem(e.name + ("" if e.works else ": not on this PC"), e.key)
            if not e.works:
                model.item(self.encoder.count() - 1).setEnabled(False)
        self.encoder.setCurrentIndex(max(0, self.encoder.findData(self.s["encoder"])))
        enc, codec = encoders.choose(self.s["encoder"], self.s["codec"])
        self.encoder_row.set_text("Your graphics card makes the video, so games keep their speed." if enc.gpu else
                                  "The processor makes the video. It works everywhere but takes time from games.")
        # formats the chosen encoder can make
        want = [enc] if self.s["encoder"] != "auto" else [e for e in encoders.ENCODERS if e.works]
        model = self.codec.model()
        for i in range(self.codec.count()):
            ok = any(self.codec.itemData(i) in e.works for e in want)
            model.item(i).setEnabled(ok)
        self.codec.setCurrentIndex(max(0, self.codec.findData(self.s["codec"])))
        self.codec_row.set_text("" if codec == self.s["codec"] else
                                f"{encoders.CODEC_NAMES.get(self.s['codec'])} isn't possible with {enc.name}; "
                                f"{encoders.CODEC_NAMES.get(codec)} is used.")
        self.codec_row.set_error("")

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
            "Only one screen is connected now." if n < 2 else
            "These are used now: Every screen is chosen on the Capture page." if on else
            "Choose Every screen on the Capture page to record all your screens in one video.")

    def _hdr_text(self):
        states = sources.hdr_states().values()
        can = any(c for c, _ in states)
        on = any(o for _, o in states)
        self.hdr_row.setEnabled(can)
        self.hdr_row.set_text(
            "None of your screens can show HDR." if not can else
            "When Windows shows the screen in HDR, it's recorded in HDR: 10-bit HEVC or AV1, for HDR screens and video "
            "sites. Off: in SDR, as most people see it. " +
            ("HDR is on now." if on else "HDR is off in Windows now (Settings › System › Display › HDR)."))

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
        self.cam.addItem("None", "")
        for n in names:
            self.cam.addItem(n if (self._cams is None or n in self._cams) else f"{n} (not found)", n)
        self.cam.setCurrentIndex(max(0, self.cam.findData(cur)))
        self.cam.blockSignals(False)
        self._card_state()
        for r in (self.cam_corner_row, self.cam_size_row, self.cam_shape_row, self.cam_zoom_row, self.cam_mirror_row,
                  self.cam_key_row, self.cam_sync_row):
            r.setEnabled(bool(cur))
        self._cam_state()
        self.cam_row.set_text("Looking for cameras…" if self._cams is None else
                              "No camera was found." if not self._cams else "")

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
            self.cam_wall_btn.setText("Take the wall again" if has_wall else "Take the wall")
        model = personkey.model_present()
        item = self.ctl["webcam_key"].model().item(self.ctl["webcam_key"].findData("person"))
        if item is not None:
            item.setEnabled(model or key == "person")
            item.setToolTip("" if model else f"The person model isn't there (bin\\{personkey.MODEL}).")
        texts = {"off": "Its background taken out: a green screen behind you, a plain wall, or anything behind you "
                        "with a person model.",
                 "green": "The green behind you is taken out. Even light on the screen, without shadows, works best.",
                 "wall": ("Taken out where the picture is like the wall's picture. Take it again when the light or "
                          "the camera's framing changes." if has_wall else
                          "First a picture of the wall: step out of the camera's view when it counts down."),
                 "person": ("A person model on the graphics card finds you and takes out everything else. It takes a "
                            "little of the graphics card while capture runs; if you're shown late, move the camera's "
                            "timing earlier." if model else
                            f"The person model isn't there (bin\\{personkey.MODEL}), so the background stays.")}
        self.cam_key_row.set_text(texts.get(key, texts["off"]))

    def _take_wall(self):
        """A countdown to step out of the picture, then the camera's picture is taken (on a worker thread)."""
        if not (self.s["webcam"] or "") or self._wall_count:
            return
        self._wall_count = 3
        self.cam_wall_btn.setEnabled(False)
        self.cam_wall_btn.setText("Step aside: 3")
        self.cam_key_row.set_error("")
        self._wall_timer.start()

    def _wall_tick(self):
        self._wall_count -= 1
        if self._wall_count > 0:
            self.cam_wall_btn.setText(f"Step aside: {self._wall_count}")
            return
        self._wall_timer.stop()
        self.cam_wall_btn.setText("Taking it…")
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
        self.mute_row.set_text("Silence on the microphone's track while it's off; the track stays." +
                               (f" Its key: {keys}." if keys else ""))
        self.ptt_key.setEnabled(bool(self.s["ptt"]))
        if self.s["mic_gate_tested"]:
            self.gate_row.set_text(f"Silence between words, so the room isn't heard. It opens at "
                                   f"{float(self.s['mic_gate_db']):.0f} dB, found by the microphone test.")
        else:
            self.gate_row.set_text("Silence between words, so the room isn't heard. Test the microphone on the "
                                   "Microphone page first: the test finds where the room ends and your voice begins.")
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
                combo_.addItem("Choose a microphone", "")
            else:
                combo_.addItem(f"Default ({d.name})" if d else "Default", "")
            for x in devs:
                combo_.addItem(x.name, x.id)
            combo_.setCurrentIndex(max(0, combo_.findData(self.s[key])))
            combo_.setToolTip(combo_.currentText())
            combo_.blockSignals(False)

    def _folder_text(self):
        f = self.s.output_folder()
        try:
            free = shutil.disk_usage(f).free / 1e9
            space = f"  ·  {free:.0f} GB free" if free >= 10 else f"  ·  {free:.1f} GB free"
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
        self.adv_btn.setText("Hide" if show else "Show")
        self.adv_btn.setIcon(theme.icon("up" if show else "down"))
        adv = encoders.Advanced.of(s)
        quality = adv.rate == "quality"
        self.quality_row.setEnabled(quality)
        self.mbps_row.setEnabled(not quality)
        if quality:
            mb = self.engine.mb_a_minute()
            self.rate_row.set_text("Constant quality: every frame as good as the Quality above, so a still screen takes "
                                   "little room." + (f" Now about {mb:.0f} MB a minute." if mb else ""))
            self.mbps_row.set_text("For Bitrate and Steady bitrate.")
        else:
            self.rate_row.set_text("Around the bitrate below, more for hard moments." if adv.rate == "vbr" else
                                   "The bitrate below all the time: a still screen takes as much room as a game.")
            mb = adv.mb_a_minute() or 0
            self.mbps_row.set_text(f"About {mb:.0f} MB a minute of picture, {mb * 60 / 1000:.1f} GB an hour.")
        try:
            enc, codec = encoders.choose(s["encoder"], s["codec"])
            name = encoders.speed_name(enc, codec, adv.speed)
            self.speed_row.set_text(f"Slower makes a better picture for the same size, and can lose frames in heavy "
                                    f"games. {enc.name}: {name}.")
        except Exception:                                   # noqa: BLE001 - the encoders aren't known yet
            self.speed_row.set_text("Slower makes a better picture for the same size, and can lose frames in heavy games.")

    def _quality_text(self):
        q = self.s["quality"]
        self.quality_row.set_text({"standard": "Good for sharing; the smallest files.",
                                   "high": "Sharp in motion. The best choice for most.",
                                   "very_high": "Fine detail in fast games; files about half as big again as High.",
                                   "near_lossless": "Hard to tell from the screen itself. Very big files: for editing."}.get(q, ""))

    def _replay_text(self):
        secs = int(self.s["replay_seconds"])
        # what the replay keeps on the disk, from the quality's usual bit rate at 1080p60 (the real figure varies)
        mbps = {"standard": 12, "high": 20, "very_high": 32, "near_lossless": 60}.get(self.s["quality"], 20)
        mb = secs * mbps / 8
        size = f"{mb / 1000:.1f} GB" if mb >= 1000 else f"{mb:.0f} MB"
        self.replay_len_row.set_text(f"Uses about {size} of disk space while it's on (at 1080p, 60 fps).")

    def _about_text(self):
        from PySide6 import __version__ as pyside
        enc, codec = encoders.choose(self.s["encoder"], self.s["codec"])
        self.about_row.set_text(f"Videos made with {encoders.summary(enc, codec)}. Made with FFmpeg, libmpv and Qt {pyside}. "
                                "Nothing you record leaves your PC.")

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
        elif key in ("system_device", "mic_device", "mic2_device"):
            self._fill_devices()
            self._sound_state()
        elif key in ("audio_lossless", "mic2"):
            self._sound_state()
        elif key in ("settings_advanced_open", "rate_control", "enc_mbps", "enc_speed"):
            self._advanced_state()
        elif key == "folder":
            self._folder_text()
        elif key in ("buffer_folder", "replay_memory", "replay_memory_gb"):
            self._buffer_text()
        elif key == "hide_from_capture":
            self.self_switch.setChecked(not v)
        elif key == "quality":
            self._quality_text()
            self._replay_text()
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
            parts = [f"“{o.title}”" + (f", which keeps {hotkeys.show(', '.join(keep))}" if keep else ", which has no key now")
                     for o, _, keep in taken]
            lost = sorted({k for _, ks, _ in taken for k in ks})
            self.notify(f"{' and '.join(lost)} is now for “{me}”. Taken from {' and '.join(parts)}.", "info", "Undo",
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
                row.set_error(f"Another program already uses {' and '.join(taken)}, so it won't work. Choose other keys.")
            elif hotkeys.ACTION[k].scope == hotkeys.EVERYWHERE and any(hotkeys.takes_over(v) for v in mine):
                v = next(v for v in mine if hotkeys.takes_over(v))
                row.set_error(f"While Hindsight runs, {v} does this in every program, in place of what it usually "
                              f"does there.", "warn")
            else:
                row.set_error("")

    def _reset_keys(self):
        for a in hotkeys.ACTIONS:
            self.s.set(a.setting, a.default)
            self.ctl[a.setting].set_keys(a.default)
        self._key_errors()

    def _choose_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Where Hindsight saves", str(self.s.output_folder()))
        if not d:
            return
        try:
            test = os.path.join(d, ".eg-write-test")
            with open(test, "w") as f:
                f.write("")
            os.remove(test)
        except OSError:
            self.notify("Hindsight can't save in that folder. Choose another one.", "bad")
            return
        self._set("folder", os.path.normpath(d))

    def _autostart(self, on: bool):
        if self._loading:
            return
        if not set_autostart(on):
            self.notify("Windows didn't allow Hindsight to start with it.", "bad")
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
            whole = " ".join([title, self._words_of(head), SEARCH_WORDS.get(key, "")]).lower()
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
        self.none_found.setText(f"Nothing in Settings matches “{text.strip()}”." if words and not found else "")
        self.none_found.setVisible(bool(words) and not found)
        self.sections.set_found(found if words else None)
        if not words:
            self._advanced_state()                  # its rows stay folded away unless opened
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
