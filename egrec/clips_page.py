"""Clips: everything saved, as cards to find, star, rename, copy and delete (with Undo); and the editor that plays one,
trims it on a timeline of pictures and sound, and saves the part in the way that suits where it's going."""
from __future__ import annotations

import math
import os
import subprocess
import threading
import time
from pathlib import Path

from dataclasses import replace as _replace

from PySide6.QtCore import QEvent, QFile, QFileInfo, QMimeData, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDrag, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QFileDialog,
                               QFileIconProvider, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QProgressBar, QScrollArea, QSplitter,
                               QSizePolicy, QSlider, QSpinBox, QStackedWidget, QStyle, QStyledItemDelegate, QToolButton, QVBoxLayout,
                               QWidget)

from . import edits, i18n
from . import eg_theme as theme
from . import exporter, hotkeys, look
from . import library as lib
from . import padlog, phone, piece_copies
from . import sequence as sq
from . import timeline as tl
from .editor_extras import INSPECTOR_W, LABEL_W, EditorExtras
from .hotkeys import Bindings
from .follow import where_at as follow_where
from .shelf import NameDialog, Shelf, ShelfPanel
from .engine import size_text
from .widgets import (Combo, DropWhenNarrow, EmptyState, LevelMeter, Segmented, WordsWhenRoom, WrapCheck, accent_button,
                      button, hline)
from .i18n import tr, trn

MIXED, SYSTEM, MIC = "PC sound and microphone", "PC sound", "Microphone"     # the track names a recording gets
MIC2, VOICES = "Microphone 2", "Microphones"         # a second microphone; the two together, without PC sound
CARD = "Capture card"                                  # a console's sound through a capture card


KIND_GLYPH = {"clip": "replay", "recording": "video", "screenshot": "camera", "audio": "mic", "export": "film"}
KIND_NAME = {"clip": tr("Clip"), "recording": tr("Recording"), "screenshot": tr("Screenshot"), "audio": tr("Sound"),
             "export": tr("Saved part")}


def kind_name(item) -> str:
    """What a file is, in a word: a sound file in the Microphone folder is a take of the microphone test."""
    if item.kind == "audio" and os.path.basename(os.path.dirname(item.path)) == "Microphone":
        return tr("Microphone take")
    return KIND_NAME.get(item.kind, tr("Clip"))


FILTERS = [(tr("All"), None), (tr("Clips"), {"clip", "export"}), (tr("Recordings"), {"recording"}), (tr("Screenshots"), {"screenshot"}),
           (tr("Sound"), {"audio"})]
BAD_CHARS = set('\\/:*?"<>|')


def clock(t: float, tenths: bool = True) -> str:
    t = max(0.0, t)
    m, s = divmod(t, 60)
    h, m = divmod(int(m), 60)
    sec = f"{s:04.1f}" if tenths else f"{int(s):02d}"
    return f"{h}:{m:02d}:{sec}" if h else f"{m}:{sec}"


def show_in_folder(path: str):
    subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])


def copy_file(paths: list[str]):
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(p) for p in paths])
    QApplication.clipboard().setMimeData(md)


# ---------------------------------------------------------------- the cards

class CardDelegate(QStyledItemDelegate):
    """A card: the picture (16:9, rounded), its length, a star; the name and when below."""

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.cache: dict[str, QPixmap] = {}

    def sizeHint(self, option, index):
        return self.view.gridSize() - QSize(2, 2)

    def _thumb(self, item) -> QPixmap | None:
        key = item.thumb
        if not key:
            return None
        pm = self.cache.get(key)
        if pm is None:
            pm = QPixmap(key)
            if pm.isNull():
                return None
            self.cache[key] = pm
        return pm

    def paint(self, p: QPainter, option, index):
        item = index.data(Qt.ItemDataRole.UserRole)
        if item is None:
            return
        k = theme.tokens()
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(option.rect).adjusted(6, 6, -6, -6)
        sel = bool(option.state & QStyle.StateFlag.State_Selected)
        hov = bool(option.state & QStyle.StateFlag.State_MouseOver)
        bg = k.accentSoft if sel else (k.raised if hov else k.panel)
        if sel:
            bg = theme.blend(k.panel, k.accent, .14)
        p.setPen(QPen(k.accent if sel else (k.border if hov else k.line), 1.5 if sel else 1))
        p.setBrush(bg)
        p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), 10, 10)
        # the picture
        th = r.width() * 9 / 16
        thumb = QRectF(r.left() + 6, r.top() + 6, r.width() - 12, th - 12 * 9 / 16)
        path = QPainterPath()
        path.addRoundedRect(thumb, 7, 7)
        p.setClipPath(path)
        p.fillRect(thumb, k.field if item.kind == "audio" else QColor("#0c0c0e"))
        pm = self._thumb(item)
        if pm is not None:
            s = max(thumb.width() / pm.width(), thumb.height() / pm.height())
            if item.kind == "audio":
                s = min(thumb.width() / pm.width(), thumb.height() / pm.height())
            w, h = pm.width() * s, pm.height() * s
            p.drawPixmap(QRectF(thumb.center().x() - w / 2, thumb.center().y() - h / 2, w, h), pm, QRectF(pm.rect()))
        else:
            theme.paint_icon(p, QRectF(thumb.center().x() - 14, thumb.center().y() - 14, 28, 28), KIND_GLYPH.get(item.kind, "film"),
                             k.text3)
        p.setClipping(False)
        # kind and length on the picture
        cap = look.tabular("Caption")
        p.setFont(cap)
        fm = QFontMetrics(cap)
        text = item.length_text()
        if text:
            tw = fm.horizontalAdvance(text) + 12
            br = QRectF(thumb.right() - tw - 6, thumb.bottom() - 22, tw, 18)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 170))
            p.drawRoundedRect(br, 5, 5)
            p.setPen(QColor("white"))
            p.drawText(br, int(Qt.AlignmentFlag.AlignCenter), text)
        kr = QRectF(thumb.left() + 6, thumb.top() + 6, 22, 22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 150))
        p.drawRoundedRect(kr, 6, 6)
        theme.paint_icon(p, kr.adjusted(4, 4, -4, -4), KIND_GLYPH.get(item.kind, "film"), QColor("white"))
        if item.starred:
            sr = QRectF(thumb.right() - 28, thumb.top() + 6, 22, 22)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawRoundedRect(sr, 6, 6)
            theme.paint_icon(p, sr.adjusted(4, 4, -4, -4), "star_fill", k.accent)
        # the words
        y = thumb.bottom() + 10
        f = theme.font("Strong")
        p.setFont(f)
        p.setPen(k.text)
        title = QFontMetrics(f).elidedText(item.title, Qt.TextElideMode.ElideRight, int(r.width() - 20))
        p.drawText(QRectF(r.left() + 10, y, r.width() - 20, 18), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), title)
        p.setFont(theme.font("Caption"))
        p.setPen(k.text2)
        sub = f"{item.when_text()}  ·  {size_text(item.size)}"
        p.drawText(QRectF(r.left() + 10, y + 20, r.width() - 20, 16),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), sub)
        p.restore()


class CardGrid(QListWidget):
    opened = Signal(str)

    MIN_W = 236

    def __init__(self):
        super().__init__()
        self.setObjectName("clipList")
        self.setViewMode(QListWidget.ViewMode.IconMode)
        self.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.setMovement(QListWidget.Movement.Static)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSpacing(0)
        self.setWordWrap(False)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.delegate = CardDelegate(self)
        self.setItemDelegate(self.delegate)
        self.itemActivated.connect(lambda it: self.opened.emit(it.data(Qt.ItemDataRole.UserRole).path))
        self.setGridSize(QSize(self.MIN_W, int(self.MIN_W * 9 / 16) + 56))
        theme.notifier.changed.connect(self._fit_cards)        # another theme: another scroll bar's width

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_cards()

    def _fit_cards(self):
        """The cards as wide as the columns that fit, in the width there is with the scroll bar's room always kept.
        Measured by the viewport, a few clips nearly filling the window never settled: the scroll bar came, the cards
        got narrower and so shorter, everything fit, the bar went, the cards grew back, and round again (about 80 times
        a second at one size in six)."""
        bar = self.verticalScrollBar()
        w = self.width() - 2 * self.frameWidth() - bar.sizeHint().width() - 2
        cols = max(1, w // self.MIN_W)
        cw = max(self.MIN_W // 2, w // cols)        # a window too narrow for one card: it's cut, not squashed
        size = QSize(cw, int((cw - 12) * 9 / 16) + 62)
        if size != self.gridSize():
            self.setGridSize(size)

    def paths(self) -> list[str]:
        return [it.data(Qt.ItemDataRole.UserRole).path for it in self.selectedItems()]

    def startDrag(self, actions):
        """The chosen files, as files: onto a collection on the left, or into a folder or a chat. Only ever copied."""
        paths = [p for p in self.paths() if os.path.exists(p)]
        if not paths:
            return
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(p) for p in paths])
        drag = QDrag(self)
        drag.setMimeData(md)
        cur = self.currentItem()
        item = cur.data(Qt.ItemDataRole.UserRole) if cur is not None and cur.isSelected() else \
            self.selectedItems()[0].data(Qt.ItemDataRole.UserRole)
        drag.setPixmap(drag_picture(item, len(paths)))
        drag.setHotSpot(drag.pixmap().rect().center())
        drag.exec(Qt.DropAction.CopyAction, Qt.DropAction.CopyAction)


def drag_picture(item, n: int) -> QPixmap:
    """What follows the pointer: the card's picture, small, with how many when there are several."""
    k = theme.tokens()
    pic = item.icon().pixmap(128, 72)
    dpr = pic.devicePixelRatioF() or 1.0
    w, h = int(pic.width() / dpr), int(pic.height() / dpr)
    out = QPixmap(int((w + 12) * dpr), int((h + 12) * dpr))
    out.setDevicePixelRatio(dpr)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setOpacity(0.9)
    p.drawPixmap(0, 12, pic)
    p.setOpacity(1.0)
    if n > 1:
        text = str(n)
        p.setFont(theme.font("Strong"))
        tw = max(22, p.fontMetrics().horizontalAdvance(text) + 12)
        r = QRectF(w + 12 - tw, 0, tw, 22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(k.accent)
        p.drawRoundedRect(r, 11, 11)
        p.setPen(k.onAccent)
        p.drawText(r, int(Qt.AlignmentFlag.AlignCenter), text)
    p.end()
    return out


# ---------------------------------------------------------------- rename

class RenameDialog(QDialog):
    def __init__(self, parent, path: str):
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowCloseButtonHint)
        self.setWindowTitle(tr("Rename"))
        self.path = Path(path)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(theme.label(tr("Name"), "Strong"))
        self.edit = QLineEdit(self.path.stem)
        self.edit.selectAll()
        self.edit.setMinimumWidth(360)
        lay.addWidget(self.edit)
        self.error = theme.label("", "Caption")
        self.error.setProperty("role", "bad")
        self.error.hide()
        lay.addWidget(self.error)
        row = QHBoxLayout()
        row.addStretch(1)
        self.ok = accent_button(tr("Rename"))
        cancel = button(tr("Cancel"))
        row.addWidget(self.ok)
        row.addWidget(cancel)
        lay.addSpacing(6)
        lay.addLayout(row)
        self.ok.clicked.connect(self._check)
        cancel.clicked.connect(self.reject)
        self.edit.textChanged.connect(lambda: self.error.hide())
        self.new_path = ""

    def showEvent(self, e):
        super().showEvent(e)
        theme.set_caption_colour(self)

    def _check(self):
        name = self.edit.text().strip().rstrip(".")
        bad = sorted(BAD_CHARS & set(name))
        if not name:
            msg = tr("Type a name.")
        elif bad:
            msg = tr("A name can't contain ") + " ".join(bad)
        else:
            new = self.path.with_name(name + self.path.suffix)
            if new == self.path:
                self.reject()
                return
            if new.exists() and new.resolve() != self.path.resolve():
                msg = tr("There's already a file with that name here.")
            else:
                self.new_path = str(new)
                self.accept()
                return
        self.error.setText(msg)
        self.error.show()


# ---------------------------------------------------------------- choosing how to save

class OptionCard(QFrame):
    """A choice with a title and a line that explains it; the chosen one has the accent's edge."""
    picked = Signal(str)

    def __init__(self, key: str, title: str, text: str):
        super().__init__()
        self.key = key
        self.on = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(title)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 9, 12, 10)
        lay.setSpacing(2)
        self.title = theme.label(i18n.name(title), "Strong")
        self.text = theme.label(text, "Caption", "dim")
        self.text.setWordWrap(True)
        lay.addWidget(self.title)
        lay.addWidget(self.text)
        self.extra = QVBoxLayout()
        self.extra.setContentsMargins(0, 6, 0, 0)
        lay.addLayout(self.extra)
        theme.notifier.changed.connect(self._style)
        self._style()

    def set_on(self, on: bool):
        self.on = on
        self._style()

    def _style(self):
        k = theme.tokens()
        border = k.accent.name() if self.on else k.line.name()
        bg = theme.blend(k.panel, k.accent, .10) if self.on else k.panel
        self.setStyleSheet(f"OptionCard {{ background: {bg.name()}; border: 1px solid {border}; border-radius: 8px; }}")

    def mousePressEvent(self, e):
        self.picked.emit(self.key)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.picked.emit(self.key)
        else:
            super().keyPressEvent(e)


# ---------------------------------------------------------------- the editor

# ---------------------------------------------------------------- the clip's sound, track by track

def fx_text(fx: edits.TrackFx) -> str:
    """A track's changes in a few words: "strong noise removal, 120 ms later, 2 parts silenced"."""
    out = [edits.CLEAN_NAME.get(k, k).lower() for k in fx.clean]
    if fx.offset:
        ms = f"{abs(fx.offset) * 1000:.0f}"
        out.append(tr("{ms} ms later", ms=ms) if fx.offset > 0 else tr("{ms} ms earlier", ms=ms))
    silent = sum(1 for p in fx.parts if p[2] <= 0)
    other = len(fx.parts) - silent
    if silent:
        out.append(trn("{n} part silenced", "{n} parts silenced", silent))
    if other:
        out.append(trn("{n} part turned up or down", "{n} parts turned up or down", other))
    text = ", ".join(out)
    return text[:1].upper() + text[1:]


def with_part(fx: edits.TrackFx, a: float, b: float, g: float) -> edits.TrackFx:
    """The track with a..b at volume g (1: as recorded), its other parts kept; parts side by side at one volume
    joined, so no ramp is heard between them."""
    out = []
    for pa, pb, pg in fx.parts:
        if pb <= a + 1e-3 or pa >= b - 1e-3:
            out.append((pa, pb, pg))
            continue
        if pa < a - 1e-3:
            out.append((pa, a, pg))
        if pb > b + 1e-3:
            out.append((b, pb, pg))
    if abs(g - 1.0) > 1e-6:
        out.append((a, b, g))
    joined: list[list] = []
    for pa, pb, pg in sorted(out):
        if joined and abs(joined[-1][1] - pa) < 1e-3 and abs(joined[-1][2] - pg) < 1e-6:
            joined[-1][1] = pb
        else:
            joined.append([pa, pb, pg])
    return edits.TrackFx(fx.offset, [tuple(x) for x in joined], list(fx.clean))


def part_gain(fx: edits.TrackFx, a: float, b: float) -> float:
    m = (a + b) / 2
    for pa, pb, g in fx.parts:
        if pa <= m <= pb:
            return g
    return 1.0


class TrackRow(QWidget):
    """One sound track in the editor's timeline: its header (name, how loud it is as the clip plays, its volume, mute,
    the headphones that pick it to be heard with the other tracks picked, and a menu of what can be changed in it: a
    part silenced or turned down, cleaned up, moved in time) and its lane, where its shape is drawn in each piece."""
    changed = Signal()
    soloed = Signal(object, bool, bool)         # the row, picked or not, alone (Ctrl was held)
    menuWanted = Signal(object)

    def __init__(self, tv, index: int, title: str, role: str, ic, on: bool = True, default_vol: int = 100,
                 picked: bool = False):
        super().__init__()
        self.index, self.title, self.role, self.default_on = index, title, role, on
        self.default_vol = default_vol
        self.default_picked = picked            # heard with the others picked when the clip opens
        self.fx = edits.TrackFx()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head = QWidget()
        head.setObjectName("trackHead")
        head.setFixedSize(tl.HEADER_W, tl.AUDIO_H)
        hl = QVBoxLayout(head)
        hl.setContentsMargins(8, 3, 8, 3)
        hl.setSpacing(1)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.badge = tl.track_badge("A")
        icon = QLabel()
        icon.setFixedSize(16, 16)
        icon.setPixmap(ic.pixmap(16, 16))
        self.name = theme.label("", "Body")
        self.name.setMinimumWidth(40)
        self.name.setToolTip(i18n.name(title))
        self.name.installEventFilter(self)              # its words shortened to its width, whenever that changes
        self._title_w = 0
        self.mute = theme.icon_button("volume", tr("Mute {title}", title=title), 14, True)
        self.mute.setFixedSize(24, 22)
        self.solo = theme.icon_button("headphones", "", 14, True)
        self.solo.setFixedSize(24, 22)
        self.solo.setAccessibleName(tr("Hear {title} with the tracks picked", title=title))
        self.more = theme.icon_button("more", "", 14)
        self.more.setFixedSize(24, 22)
        self.more.setAccessibleName(tr("Change {title}", title=title))
        self.more.clicked.connect(lambda: self.menuWanted.emit(self))
        top.addWidget(self.badge)
        top.addWidget(icon)
        top.addWidget(self.name, 1)
        top.addWidget(self.mute)
        top.addWidget(self.solo)
        top.addWidget(self.more)
        hl.addLayout(top)
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 200)
        self.volume.setValue(default_vol)
        self.volume.setFixedHeight(16)
        self.volume.setAccessibleName(tr("{title} volume", title=title))
        self.volume.setToolTip(tr("{title}: as it was recorded at 100 %", title=title) if role != "music" else
                               tr("The music's volume: under a voice, 30 to 50 % is about right"))
        self.pct = QLabel(f"{default_vol}%")
        self.pct.setFont(look.tabular("Caption"))
        self.pct.setProperty("role", "dim")
        self.pct.setFixedWidth(34)
        self.meter = LevelMeter(channels=2, compact=True)
        self.meter.setFixedWidth(52)
        self.meter.setAccessibleName(tr("{title} level", title=title))
        self.meter.setToolTip(tr("How loud {title} is as the clip plays, at the volume chosen", title=title))
        bottom.addSpacing(32)
        bottom.addWidget(self.volume, 1)
        bottom.addWidget(self.pct)
        bottom.addWidget(self.meter)
        hl.addLayout(bottom)
        self.lane = tl.SoundsLane(tv) if role == "sounds" else tl.AudioLane(tv, music=role == "music")
        self.lane.setToolTip(tr("The music: drag it to start it later or earlier") if role == "music" else
                             tr("Sound effects: drag one to move it, right-click one for more") if role == "sounds" else "")
        lay.addWidget(head)
        lay.addWidget(self.lane, 1)
        self.volume.valueChanged.connect(self._vol)
        self.mute.toggled.connect(self._muted)
        # clicked, not toggled: only a person picks; Reset and Undo set it and tell the mixer themselves
        self.solo.clicked.connect(lambda v: self.soloed.emit(
            self, v, bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier)))
        self.solo.toggled.connect(self._picked_shown)
        self.solo.setChecked(picked)
        self._picked_shown(picked)
        self._shown_on(on)
        self.set_fx(self.fx, emit=False)

    def eventFilter(self, obj, e):
        if obj is self.name and e.type() == QEvent.Type.Resize:
            w = self.name.width()
            if w != self._title_w:
                self._title_w = w
                self.name.setText(self.name.fontMetrics().elidedText(i18n.name(self.title), Qt.TextElideMode.ElideRight, w))
        return super().eventFilter(obj, e)

    @property
    def on(self) -> bool:
        return not self.mute.isChecked()

    @property
    def gain(self) -> float:
        return self.volume.value() / 100.0

    @property
    def picked(self) -> bool:
        return self.solo.isChecked()

    def level_default(self) -> bool:
        return self.on == self.default_on and self.volume.value() == self.default_vol and self.picked == self.default_picked

    def is_default(self) -> bool:
        return self.level_default() and self.fx.is_default()

    def set_fx(self, fx: edits.TrackFx, emit: bool = True):
        self.fx = fx
        self.lane.set_parts(list(fx.parts))
        what = fx_text(fx)
        theme.set_button_icon(self.more, "more", "accent" if what else "auto")
        if self.role == "music":
            self.more.setToolTip(tr("The music: where it starts, its fade, another song"))
        elif self.role == "sounds":
            self.more.setToolTip(tr("Sound effects: add one at the playhead, or take them all away"))
        else:
            self.more.setToolTip(tr("Change {title}: the piece at the playhead silenced or turned down, cleaned up, moved in time", title=self.title) + (tr("\nNow: {what}", what=what) if what else ""))
        if emit:
            self.changed.emit()

    def reset(self):
        for w in (self.volume, self.mute, self.solo):
            w.blockSignals(True)
        self.volume.setValue(self.default_vol)
        self.pct.setText(f"{self.default_vol}%")
        self.mute.setChecked(not self.default_on)
        self.solo.setChecked(self.default_picked)
        for w in (self.volume, self.mute, self.solo):
            w.blockSignals(False)
        self.set_fx(edits.TrackFx(), emit=False)
        self._shown_on(self.default_on)
        self._picked_shown(self.default_picked)

    def _picked_shown(self, picked: bool):
        theme.set_button_icon(self.solo, "headphones", "accent" if picked else "auto")
        self.solo.setToolTip(
            tr("{title} is picked: only the tracks picked are heard. Click to leave it out; Ctrl+click to hear it "
               "alone", title=self.title) if picked else
            tr("Pick {title}: only the tracks picked are heard (\"Selected\" above the tracks). Ctrl+click: {title} "
               "alone", title=self.title))

    def _vol(self, v: int):
        self.pct.setText(f"{v}%")
        self.changed.emit()

    def _muted(self, muted: bool):
        self._shown_on(not muted)
        self.changed.emit()

    def _shown_on(self, on: bool):
        for w in (self.volume, self.pct):
            w.setEnabled(on)
        if self.mute.isChecked() == on:
            self.mute.blockSignals(True)
            self.mute.setChecked(not on)
            self.mute.blockSignals(False)
        theme.set_button_icon(self.mute, "volume" if on else "mute", "auto" if on else "accent")
        self.mute.setToolTip(tr("Mute {title}: not heard, and not in what you hear when you save", title=self.title) if on else
                             tr("{title} is muted: click to hear it again", title=self.title))
        self.lane.set_off(not on)
        if not on:
            self.meter.clear()

    def show_level(self, lv, gain: float):
        """lv: (left peak, right peak, left RMS, right RMS) in dB, or None; gain: the volume it's heard at."""
        if lv is None or gain <= 0:
            if self.meter.active:
                self.meter.clear()
            return
        g = 20 * math.log10(gain)
        self.meter.set_levels((lv[0] + g, lv[1] + g), (lv[2] + g, lv[3] + g), max(lv[0], lv[1]) + g >= 0)


class TrackMixer(QWidget):
    """The clip's sound in the timeline, like Sound on the Capture page: PC sound with the programs in it, the capture
    card, and each microphone, a row each (A1, A2…: a header and a lane), and music under it. Turning a program up,
    down or off makes PC sound out of the programs' tracks, as recording does. What's heard is what "What you hear"
    saves. Add music and Reset sit in the timeline's tool bar."""
    changed = Signal()
    menuWanted = Signal(object)
    musicWanted = Signal()
    soundWanted = Signal()

    def __init__(self, settings, tv):
        super().__init__()
        self.s = settings
        self.tv = tv
        self.rows: list[TrackRow] = []
        self.levels: list[list] = []
        self.mixed: int | None = None           # the track with PC sound and the microphone together
        self.known = False                      # Hindsight's own tracks (PC sound, microphone, programs)
        self.n_tracks = 0
        self.music: edits.Music | None = None
        self.music_row: TrackRow | None = None
        self.music_levels: list = []
        self.music_at = 0.0                     # where the player plays the music from (its time)
        self.sounds: list[edits.Sound] = []     # sound effects, in the saved part's time
        self.sounds_row: TrackRow | None = None
        self.src_of = lambda t: t               # the player's time -> the recording's (the levels are in that)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.body = QWidget()
        bl = QVBoxLayout(self.body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        self.body_lay = bl
        lay.addWidget(self.body)
        self.note = theme.label("", "Caption", "dim")
        self.note.setWordWrap(True)
        self.note.setContentsMargins(10, 6, 10, 6)
        lay.addWidget(self.note)
        lay.addStretch(1)
        self.music_btn = button(tr("Add music"), "ghost", "music")
        self.music_btn.setToolTip(tr("Music under the clip, at a volume you choose; it fades out at the end"))
        self.music_btn.clicked.connect(self.musicWanted)
        self.sound_btn = button(tr("Add a sound"), "ghost", "wave")
        self.sound_btn.setToolTip(tr("A sound effect of your own, heard at the playhead (a whoosh, a hit, a laugh…)"))
        self.sound_btn.clicked.connect(self.soundWanted)
        self.reset_btn = button(tr("Reset sound"), "ghost", "refresh")
        self.reset_btn.setToolTip(tr("Every track back as it was recorded"))
        self.reset_btn.clicked.connect(self.reset)
        # what's heard: every track that isn't muted, or only those picked with their headphones
        self.hear = Segmented([tr("All tracks"), tr("Selected")], snug=True, whole=True, icons=["layers", "headphones"])
        self.hear.setAccessibleName(tr("Tracks heard"))
        self.hear.setToolTip(tr("All tracks: every track that isn't muted is heard.\nSelected: only the tracks picked "
                                "with their headphones button."))
        self.hear.changed.connect(self._hear_chosen)
        self._last_picked: set = set()         # the tracks picked before All tracks was chosen, for Selected again
        self._hint = ""
        self._note()

    # building
    def _row(self, i: int, title: str, role: str, ic, on: bool = True, vol: int = 100, picked: bool = False) -> TrackRow:
        r = TrackRow(self.tv, i, title, role, ic, on, vol, picked)
        r.changed.connect(self._changed)
        r.soloed.connect(self._solo)
        r.menuWanted.connect(self.menuWanted)
        return r

    def load(self, item, titles: list | None = None):
        self.set_music(None, emit=False)
        self.set_sounds([], emit=False)
        while self.body_lay.count():
            w = self.body_lay.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        self.rows, self.levels = [], []
        self._last_picked, self._hint = set(), ""
        titles = list(titles if titles is not None else (item.tracks or [])) if item else []
        progs = list(getattr(item, "programs", []) or []) if item else []
        self.n_tracks = len(titles)
        self.known = any(t in (MIXED, SYSTEM, MIC, MIC2, CARD) for t in titles)
        self.mixed = titles.index(MIXED) if MIXED in titles and (SYSTEM in titles or MIC in titles) else None
        if self.mixed is None and VOICES in titles and MIC in titles and MIC2 in titles:
            self.mixed = titles.index(VOICES)
        dim = lambda name: theme.icon(name, "dim")          # noqa: E731

        def add(i: int, role: str, ic, picked: bool = False):
            r = self._row(i, titles[i], role, ic, True, 100, picked)
            self.rows.append(r)
            self.body_lay.addWidget(r)

        if self.known:
            others = [i for i, t in enumerate(titles) if t not in (MIXED, SYSTEM, MIC, MIC2, CARD) and i != self.mixed]
            if SYSTEM in titles:
                add(titles.index(SYSTEM), "system", dim("volume"))
            elif self.mixed is None and MIXED in titles:
                add(titles.index(MIXED), "mixed", dim("volume"))
            if CARD in titles:
                add(titles.index(CARD), "card", dim("game"))
            for i in others:
                add(i, "program", self._program_icon(titles[i], progs[i] if i < len(progs) else []))
            if MIC in titles:
                add(titles.index(MIC), "mic", dim("mic"))
            if MIC2 in titles:
                add(titles.index(MIC2), "mic2", dim("mic"))
        else:
            # another program's file: its tracks may each hold all of it (OBS's first track has everything, the
            # others parts of it), so it starts as players play it, the first track picked; All tracks hears them all
            for i in range(len(titles)):
                add(i, "other", dim("volume"), picked=i == 0 and len(titles) > 1)
        self._number()
        self.setVisible(len(titles) >= 1)
        self._changed()

    def _number(self):
        for n, r in enumerate(self._all_rows(), 1):
            r.badge.setText(f"A{n}")

    @staticmethod
    def _program_icon(title: str, prog: list):
        if title == "Game":
            return theme.icon("game", "dim")
        for p in prog or []:
            path = p.get("path", "") if isinstance(p, dict) else ""
            if path and os.path.exists(path):
                ic = QFileIconProvider().icon(QFileInfo(path))
                if not ic.isNull():
                    return ic
        return theme.icon("apps", "dim")

    # music
    def set_music(self, path: str | None, emit: bool = True):
        if self.music_row is not None:
            self.body_lay.removeWidget(self.music_row)
            self.music_row.hide()
            self.music_row.deleteLater()
            self.music_row = None
        self.music, self.music_levels = None, []
        if path:
            self.music = edits.Music(path)
            self.music_row = self._row(-1, Path(path).stem, "music", theme.icon("music", "dim"), True, 50)
            self.body_lay.addWidget(self.music_row)
            self._number()
        self._music_shift()
        self.music_btn.setVisible(self.music is None)
        if emit:
            self._changed()

    # sound effects
    def set_sounds(self, sounds: list, emit: bool = True):
        """The sound effects (their row under the tracks while there are any)."""
        self.sounds = list(sounds)
        if not self.sounds and self.sounds_row is not None:
            self.body_lay.removeWidget(self.sounds_row)
            self.sounds_row.hide()
            self.sounds_row.deleteLater()
            self.sounds_row = None
        elif self.sounds and self.sounds_row is None:
            self.sounds_row = self._row(-2, "Sound effects", "sounds", theme.icon("wave", "dim"), True, 100)
            self.body_lay.addWidget(self.sounds_row)
        if self.sounds_row is not None:
            self.sounds_row.lane.set_sounds(self.sounds)
        self._number()
        if emit:
            self._changed()

    def sounds_gain(self) -> float:
        r = self.sounds_row
        picked = self.picked()
        if r is None or not r.on or (picked is not None and r not in picked):
            return 0.0
        return r.gain

    def edit_sounds(self) -> list:
        """The sound effects as they're saved: at the row's volume (none while it's muted)."""
        g = self.sounds_gain()
        return [_replace(x, gain=x.gain * g) for x in self.sounds] if g > 0 else []

    def set_music_options(self, start: float | None = None, fade: bool | None = None, duck: bool | None = None):
        if self.music is None:
            return
        self.music = _replace(self.music, start=self.music.start if start is None else max(0.0, start),
                              fade=self.music.fade if fade is None else fade,
                              duck=self.music.duck if duck is None else duck)
        self._music_shift()
        self._changed()

    def set_music_levels(self, levels: list):
        self.music_levels = levels or []
        if self.music_row is not None:
            self.music_row.lane.set_levels(self.music_levels, exporter.LEVEL_STEP)

    def _music_shift(self):
        self.tv.music_start = self.music.start if self.music is not None else None
        if self.music_row is not None:
            self.music_row.lane._dirty()

    def music_gain(self) -> float:
        r = self.music_row
        picked = self.picked()
        if r is None or not r.on or (picked is not None and r not in picked):
            return 0.0
        return r.gain

    def edit_music(self) -> edits.Music | None:
        g = self.music_gain()
        return _replace(self.music, gain=g) if self.music is not None and g > 0 else None

    # what's heard
    def _all_rows(self) -> list[TrackRow]:
        return self.rows + ([self.music_row] if self.music_row is not None else []) + \
            ([self.sounds_row] if self.sounds_row is not None else [])

    def _role(self, role: str) -> TrackRow | None:
        return next((r for r in self.rows if r.role == role), None)

    def _programs(self) -> list[TrackRow]:
        return [r for r in self.rows if r.role == "program"]

    def programs_changed(self) -> bool:
        return any(not r.on or r.volume.value() != 100 or not r.fx.is_default() for r in self._programs())

    def level_default(self) -> bool:
        """Every track on or off, and as loud, as recorded (changes inside a track aside)."""
        return all(r.level_default() for r in self.rows)

    def tracks_default(self) -> bool:
        return all(r.is_default() for r in self.rows)

    def is_default(self) -> bool:
        return self.tracks_default() and self.music is None and not self.sounds

    def picked(self) -> list[TrackRow] | None:
        """The tracks picked with their headphones (only those are heard then: Selected), or None (All tracks)."""
        return [r for r in self._all_rows() if r.picked] or None

    def heard(self) -> list[tuple[int, float]]:
        """The tracks heard, each with its volume (1.0 as recorded): every track that isn't muted, or (Selected) those
        picked that aren't. A muted track is never heard, picked or not. A program's track is in PC sound, so PC sound
        heard brings it once: picking both doesn't double it, and a program changed (turned up, down or off) makes PC
        sound out of the programs' tracks, as recording does."""
        picked = self.picked()
        rows = [r for r in self.rows if picked is None or r in picked]
        out = []
        if not self.known:
            out = [(r.index, r.gain) for r in rows if r.on]
        else:
            pc = self._role("system") or self._role("mixed")
            progs = [r for r in self._programs() if r.on] if pc is None or pc.on else []    # in PC sound: off with it
            if pc is not None and pc in rows and pc.on:
                if pc.role == "system" and self.programs_changed():
                    out += [(r.index, r.gain * pc.gain) for r in progs]
                else:
                    out.append((pc.index, pc.gain))
            else:
                out += [(r.index, r.gain) for r in progs if r in rows]          # a program picked without PC sound
            for role in ("card", "mic", "mic2"):
                r = self._role(role)
                if r is not None and r in rows and r.on:
                    out.append((r.index, r.gain))
        return [(i, g) for i, g in out if g > 0]

    def export_fx(self, combine: bool = True) -> dict:
        """Each track's changes, for the save. combine: PC sound made of the programs' tracks (they stand in for it)
        gives them PC sound's changes."""
        out = {r.index: r.fx for r in self.rows if not r.fx.is_default()}
        pc = self._role("system")
        if combine and pc is not None and not pc.fx.is_default() and self.programs_changed():
            for r in self._programs():
                out[r.index] = r.fx.combined(pc.fx)
        return out

    def fx_state(self) -> dict:
        """Every track's changes (for Undo)."""
        return {r.index: r.fx for r in self.rows}

    def set_fx_state(self, state: dict):
        for r in self.rows:
            r.set_fx((state or {}).get(r.index, edits.TrackFx()), emit=False)
        self._changed()

    def sound_key(self) -> str:
        """What's heard in the exporter's words: "none", "t:2", or "mix:1@0.8,2"."""
        heard = self.heard()
        if not heard:
            return "none"
        made = [r for r in (self._role("system"), self._role("mic"), self._role("mic2"), self._role("card"))
                if r is not None]
        if self.mixed is not None and len(made) >= 2 and all(r.fx.is_default() for r in made) and \
                sorted(heard) == sorted((r.index, 1.0) for r in made):
            return f"t:{self.mixed}"
        if len(heard) == 1 and abs(heard[0][1] - 1.0) < 1e-6:
            return f"t:{heard[0][0]}"
        return "mix:" + ",".join(f"{i}@{g:.3f}" for i, g in heard)

    def playback(self, music_aid: int | None = None, end: float = 0.0, map_parts=None, sound_aids: dict | None = None,
                 at_of=None) -> tuple[int | None, str]:
        """For the player: (mpv's audio id, or None for no sound; or a graph mixing the tracks heard, each with its
        changes, the music and the sound effects). The player plays the timeline: map_parts puts a track's parts (in
        the recording's time) where the timeline shows them; end is where the part saved ends there; sound_aids: each
        sound effect's file's audio id; at_of: a moment of the saved part, in the timeline's time."""
        key = self.sound_key()
        srcs = [] if key == "none" else [(int(key[2:]), 1.0)] if key.startswith("t:") else self.heard()
        fx = self.export_fx(True)
        mg = self.music_gain() if music_aid is not None and self.music is not None else 0.0
        sg = self.sounds_gain() if sound_aids else 0.0
        effects = []                            # (audio id, where it starts in the player's time, volume)
        for x in self.sounds if sg > 0 else []:
            aid = sound_aids.get(x.path)
            at = at_of(x.at) if at_of is not None else x.at
            if aid is not None and at is not None:
                effects.append((aid, at, x.gain * sg))
        if not srcs and mg <= 0 and not effects:
            return None, ""
        if len(srcs) == 1 and mg <= 0 and not effects and abs(srcs[0][1] - 1.0) < 1e-6 and srcs[0][0] not in fx:
            return srcs[0][0] + 1, ""
        chains = []
        mic = self._role("mic")                 # music made quieter while the microphone (heard) has someone talking
        duck = mg > 0 and getattr(self.music, "duck", False) and mic is not None and \
            any(i == mic.index and g > 0 for i, g in srcs)
        for n, (i, g) in enumerate(srcs):
            tf = fx.get(i)
            if tf is not None and map_parts is not None and tf.parts:
                tf = _replace(tf, parts=map_parts(tf.parts))
            f = edits.track_chain(tf, 0.0, preview=True)
            if duck and i == mic.index:
                chains.append(f"[aid{i + 1}]{f + ',' if f else ''}volume={g:.4f},asplit=2[m{n}][scr];"
                              f"[scr]{edits.STEREO}[sc]")
            else:
                chains.append(f"[aid{i + 1}]{f + ',' if f else ''}volume={g:.4f}[m{n}]")
        if mg > 0:
            m = self.music
            d = self.music_at
            f = ["aresample=48000", "aformat=channel_layouts=stereo", f"volume={mg:.4f}"]
            if d > 0:
                f.append(f"adelay=delays={int(round(d * 1000))}:all=1")
            if end > d + 0.5:
                f.append(f"atrim=end={end:.3f}")
                if m.fade and end - d > 3:
                    f.append(f"afade=t=out:st={end - 2:.3f}:d=2")
            if duck:
                chains.append(f"[aid{music_aid}]{','.join(f)}[mus];[mus][sc]{edits.DUCK}[m{len(chains)}]")
            else:
                chains.append(f"[aid{music_aid}]{','.join(f)}[m{len(chains)}]")
        mixed = [f"[m{n}]" for n in range(len(chains))]     # each chain so far ends in [m<its place>]
        if effects:                             # each file's sound split for each time it's used
            uses: dict[int, list[int]] = {}
            for n, (aid, _at, _g) in enumerate(effects):
                uses.setdefault(aid, []).append(n)
            pads: dict[int, str] = {}
            for aid, ns in uses.items():
                if len(ns) == 1:
                    pads[ns[0]] = f"[aid{aid}]"
                else:
                    outs = [f"[fs{aid}_{k}]" for k in range(len(ns))]
                    chains.append(f"[aid{aid}]asplit={len(ns)}{''.join(outs)}")
                    for k, n in enumerate(ns):
                        pads[n] = outs[k]
            for n, (aid, at, g) in enumerate(effects):
                d = f",adelay=delays={int(round(at * 1000))}:all=1" if at > 0 else ""
                chains.append(f"{pads[n]}aresample=48000,aformat=channel_layouts=stereo,volume={g:.4f}{d}[fx{n}]")
                mixed.append(f"[fx{n}]")
        if len(mixed) == 1:
            return None, ";".join(chains[:-1] + [chains[-1].rsplit("[", 1)[0] + "[ao]"])
        return None, ";".join(chains) + f";{''.join(mixed)}amix=inputs={len(mixed)}:normalize=0:dropout_transition=0[ao]"

    def describe(self) -> str:
        heard = self.heard()
        titles = {r.index: r.title for r in self.rows}
        text = exporter.mix_name([titles.get(i, tr("Track {value}", value=i + 1)) for i in range(max(titles) + 1)], heard, shown=True) \
            if heard and titles else ""
        if self.music_gain() > 0:
            text = tr("{text_} and music", text_=text) if text else tr("Music")
        return text

    # changes
    @staticmethod
    def _set_picked(r: TrackRow, on: bool):
        r.solo.blockSignals(True)
        r.solo.setChecked(on)
        r.solo.blockSignals(False)
        r._picked_shown(on)

    def _solo(self, row: TrackRow, on: bool, alone: bool):
        """A track's headphones clicked: picked to be heard with the others picked, or left out; with Ctrl, heard
        alone (the others unpicked)."""
        if alone:
            for r in self._all_rows():
                self._set_picked(r, r is row)
        self._hint = ""
        self._changed()

    def _hear_chosen(self, i: int):
        """All tracks / Selected chosen. All tracks lets go of the tracks picked (kept, so Selected brings them back)."""
        if self._syncing:
            return
        picked = self.picked()
        if i == 0 and picked:
            self._last_picked = {r.index for r in picked}
            for r in picked:
                self._set_picked(r, False)
        elif i == 1 and not picked:
            back = [r for r in self._all_rows() if r.index in self._last_picked]
            if not back:
                self._hint = tr("Pick the tracks to hear with their headphones button.")
            for r in back:
                self._set_picked(r, True)
        self._changed()

    _syncing = False

    def _changed(self):
        pc = self._role("system")
        if pc is not None:
            for r in self._programs():
                r.setEnabled(pc.on)         # as on the Capture page: no PC sound, none of the programs in it
        self._syncing = True
        self.hear.set_current(1 if self.picked() else 0)
        self._syncing = False
        self.reset_btn.setVisible(bool(self.rows) and not self.tracks_default())
        self._note()
        self._hint = ""                     # said once: the next change takes it away
        self.changed.emit()

    def _note(self):
        text = self._hint
        pc = self._role("system")
        picked = self.picked()
        if not text and pc and pc.on and self.programs_changed() and (picked is None or pc in picked):
            text = (tr("While a program is turned up, down or muted, PC sound is made of the programs' own tracks: "
                    "Windows' own sounds (notifications) and programs without a track are left out."))
        self.note.setText(text)
        self.note.setVisible(bool(text))

    def reset(self):
        before = self.tv.state()
        for r in self._all_rows():
            r.reset()
        self._changed()
        self.tv.commit(before, tr("Reset sound"))

    # the levels: the lanes' shapes and the meters
    def set_levels(self, levels: list):
        self.levels = levels or []
        for r in self.rows:
            if 0 <= r.index < len(self.levels):
                r.lane.set_levels(self.levels[r.index], exporter.LEVEL_STEP)

    def show_at(self, t: float, playing: bool):
        """t: the player's time."""
        heard = dict(self.heard()) if playing else {}
        k = int(self.src_of(t) / exporter.LEVEL_STEP)
        pc = self._role("system")
        for r in self.rows:
            lv = None
            if playing and r.index < len(self.levels) and 0 <= k < len(self.levels[r.index]):
                lv = self.levels[r.index][k]
            if r.index in heard:
                g = heard[r.index]
            elif r.role == "program" and pc is not None and r.index not in heard and pc.index in heard and r.on:
                g = r.gain                  # in PC sound, as it was recorded
            else:
                g = 0.0
            r.show_level(lv, g)
        if self.music_row is not None and self.music is not None:
            r = self.music_row
            km = int((t - self.music_at) / exporter.LEVEL_STEP)
            lv = self.music_levels[km] if playing and 0 <= km < len(self.music_levels) else None
            r.show_level(lv, self.music_gain() if playing else 0.0)


def edit_titles(item) -> list[str]:
    """The sound tracks the editor works with: the file's, or "Sound" for its one track (a file with one track lists
    none)."""
    if item is None or item.kind == "screenshot":
        return []
    return list(item.tracks or []) or (["Sound"] if getattr(item, "audio", 0) or item.kind == "audio" else [])


class Editor(QWidget, EditorExtras):
    back = Signal()
    deleteRequested = Signal(str)
    fullScreenWanted = Signal(bool)         # the picture alone, as big as the screen (the window does the rest)
    _ready = Signal(object)

    def __init__(self, settings, library, notify):
        super().__init__()
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.s, self.library, self.notify = settings, library, notify
        self.item = None
        self.view = None
        self.full = False
        self.exporter = exporter.Exporter(settings)
        self.exporter.progress.connect(self._progress)
        self.exporter.finished.connect(self._exported)
        self._ready.connect(lambda fn: fn())
        self._last_saved = ""
        self.tracks: list[str] = []         # the clip's sound tracks, as the editor names them
        self._music_aid: int | None = None  # the music's sound in the player
        self._sound_aids: dict = {}         # each sound effect's file's sound in the player

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        # the strip at the top (its empty space still moves the window: the window buttons sit over its right end)
        strip = QWidget()
        strip.setObjectName("toolStrip")
        strip.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        strip.setFixedHeight(52)
        sl = QHBoxLayout(strip)
        sl.setContentsMargins(12, 10, 160, 6)
        sl.setSpacing(6)
        self.back_btn = button(tr("Clips"), "ghost", "back")
        self.back_btn.setToolTip(theme.tip(tr("Back to all clips"), "Esc"))
        self.back_btn.clicked.connect(self.close_clip)
        sl.addWidget(self.back_btn)
        sl.addSpacing(6)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.title = theme.label("", "Subtitle")
        self.sub = theme.label("", "Caption", "dim")
        titles.addWidget(self.title)
        titles.addWidget(self.sub)
        sl.addLayout(titles, 1)
        self.star_btn = theme.icon_button("star", tr("Star"), 16, True)
        self.star_btn.toggled.connect(self._star)
        self.rename_btn = theme.icon_button("rename", tr("Rename (F2)"), 16)
        self.rename_btn.clicked.connect(self._rename)
        self.folder_btn = theme.icon_button("folder", tr("Show in folder"), 16)
        self.folder_btn.clicked.connect(lambda: self.item and show_in_folder(self.item.path))
        self.copy_btn = theme.icon_button("copy", tr("Copy the file, to paste in a chat or folder (Ctrl+C)"), 16)
        self.copy_btn.clicked.connect(self._copy)
        self.phone_btn = theme.icon_button("phone", tr("Send to your phone"), 16)
        self.phone_btn.clicked.connect(lambda: self.item and phone.send(self.window(), self.item.path, self.item.thumb))
        self.delete_btn = theme.icon_button("delete", tr("Delete (Del)"), 16)
        self.delete_btn.clicked.connect(lambda: self.item and self.deleteRequested.emit(self.item.path))
        for b in (self.star_btn, self.rename_btn, self.copy_btn, self.phone_btn, self.folder_btn, self.delete_btn):
            sl.addWidget(b)
        root.addWidget(strip)
        self.strip = strip

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        root.addLayout(body, 1)
        # the timeline's state: the pieces, the playhead, the tools (timeline.py); its widgets below
        self.tv = tl.TimeView(settings)
        self.seq = self.tv.seq
        self.tv.seek.connect(self._seek)
        self.tv.edited.connect(self._timeline_edited)
        self.tv.message.connect(lambda text, role: self.notify(text, role))
        self.tv.contextWanted.connect(self._piece_menu)
        self.tv.musicMoved.connect(lambda s: self.mixer.set_music_options(start=s))
        self.tv.soundMoved.connect(self._sound_moved)
        self.tv.soundMenu.connect(self._sound_menu)
        self.tv.extra_get = lambda: (self.mixer.fx_state(), self._look_values(), tuple(self.mixer.sounds))
        self.tv.extra_set = self._extra_set
        self._played: list | None = None           # what the player was given: the timeline's pieces
        self.copies = piece_copies.PieceCopies(self.s)       # pieces played another way, made so for the player
        self.copies.ready.connect(self._copy_made)
        self._skip_to: float | None = None
        self._shuttle = 0                           # J/K/L: 0 stopped, 1 2 4 8 forward, -1 -2 -4 -8 back
        self._back = QTimer(self, interval=50, timeout=self._shuttle_back)
        self._save_tl = QTimer(self, singleShot=True, interval=700, timeout=self._store_timeline)
        self._back_at = 0.0
        self._pending_tl = None                     # a timeline kept with the clip, waiting for its length
        # the picture and its controls over the timeline; the line between them can be dragged
        self.split = QSplitter(Qt.Orientation.Vertical)
        self.split.setObjectName("editorSplit")
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(7)
        body.addWidget(self.split, 1)
        monitor = QWidget()
        left = QVBoxLayout(monitor)
        left.setContentsMargins(16, 12, 16, 4)
        self.monitor_lay = left
        left.setSpacing(0)
        self.stage = QFrame()
        self.stage.setStyleSheet("QFrame { background: #000000; border-radius: 8px; }")
        self.stage.setMinimumHeight(140)
        self.stage_lay = QVBoxLayout(self.stage)
        self.stage_lay.setContentsMargins(0, 0, 0, 0)
        left.addWidget(self.stage, 1)
        self.audio_badge = QLabel()
        self.audio_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.audio_badge.setStyleSheet("background: transparent; color: #a0a0aa;")

        # transport, as under Premiere's program monitor
        trow = QWidget()
        trow.setObjectName("transportRow")
        trl = QHBoxLayout(trow)
        trl.setContentsMargins(0, 8, 0, 2)
        trl.setSpacing(2)
        self.time = tl.TimecodeEdit()
        self.time.entered.connect(self._typed_time)
        self.speed_badge = theme.label("", "Caption", "accent")
        self.speed_badge.setFixedWidth(34)
        self.speed_badge.hide()                 # only while playing faster or backwards: room for the rest
        trl.addWidget(self.time)
        trl.addWidget(self.speed_badge)
        trl.addStretch(1)
        self.in_mark_btn = tl.tool_button("mark_in", tr("Mark In"))
        self.in_mark_btn.clicked.connect(self.set_in)
        self.out_mark_btn = tl.tool_button("mark_out", tr("Mark Out"))
        self.out_mark_btn.clicked.connect(self.set_out)
        self.go_in_btn = tl.tool_button("go_in", tr("Go to In"))
        self.go_in_btn.clicked.connect(self._go_in)
        self.prev_btn = theme.icon_button("frame_prev", tr("One frame back (←)"), 16)
        self.prev_btn.clicked.connect(lambda: self._step(-1))
        self.play_btn = theme.icon_button("play", tr("Play (Space)"), 18)
        self.play_btn.clicked.connect(self._toggle)
        self.next_btn = theme.icon_button("frame_next", tr("One frame on (→)"), 16)
        self.next_btn.clicked.connect(lambda: self._step(1))
        self.go_out_btn = tl.tool_button("go_out", tr("Go to Out"))
        self.go_out_btn.clicked.connect(self._go_out)
        self.extract_btn = tl.tool_button("extract", tr("Extract"))
        self.extract_btn.clicked.connect(self.tv.extract)
        for w in (self.in_mark_btn, self.out_mark_btn):
            trl.addWidget(w)
        trl.addSpacing(10)
        for w in (self.go_in_btn, self.prev_btn, self.play_btn, self.next_btn, self.go_out_btn):
            trl.addWidget(w)
        trl.addSpacing(10)
        trl.addWidget(self.extract_btn)
        trl.addStretch(1)
        trl.addWidget(self._frame_button())
        trl.addSpacing(6)
        vol_icon = QLabel()
        vol_icon.setPixmap(theme.icon("volume", "dim").pixmap(16, 16))
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 150)
        self.volume.setValue(100)
        self.volume.setFixedWidth(84)
        self.volume.setAccessibleName(tr("Volume"))
        self.volume.setToolTip(tr("How loud you hear it (not saved)"))
        self.volume.valueChanged.connect(lambda v: self.view and self.view.set_volume(v))
        trl.addWidget(vol_icon)
        trl.addWidget(self.volume)
        trl.addSpacing(10)
        self.length_label = QLabel("")
        self.length_label.setFont(look.tabular("Body"))
        self.length_label.setProperty("role", "dim")
        self.length_label.setToolTip(tr("How long the part saved is: In to Out, without the pieces left out"))
        trl.addWidget(self.length_label)
        trl.addSpacing(6)
        self.full_btn = theme.icon_button("fullscreen", tr("Full screen"), 16)
        self.full_btn.clicked.connect(lambda: self.set_full(True))
        trl.addWidget(self.full_btn)
        left.addWidget(trow)
        self.transport = trow
        # a small window: the volume (not saved) goes first, then This frame and Extract (in the timeline's menu too)
        self._transport_fit = DropWhenNarrow(trow, [(vol_icon, self.volume), (self.frame_btn,), (self.extract_btn,)])
        self.split.addWidget(monitor)

        # the timeline: its tool bar, then the tools, ruler and lanes
        self.mixer = TrackMixer(settings, self.tv)
        self.mixer.changed.connect(lambda: self._sound_apply.start())
        self.mixer.menuWanted.connect(self._row_menu)
        self.mixer.musicWanted.connect(self._add_music)
        self.mixer.soundWanted.connect(self._add_sound)
        self.mixer.src_of = lambda t: self.seq.src_at(t)[1]
        bar = QWidget()
        bar.setObjectName("timelineBar")
        bar.setFixedHeight(38)
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(8, 4, 8, 4)
        bl.setSpacing(2)
        self.snap_btn = tl.tool_button("magnet", "", checkable=True)
        self.snap_btn.setChecked(bool(settings["editor_snap"]))
        self.snap_btn.toggled.connect(self.tv.set_snapping)
        self.marker_btn = tl.tool_button("flag", "")
        self.marker_btn.clicked.connect(self.add_marker)
        self.cut_btn = tl.tool_button("cut", "")
        self.cut_btn.clicked.connect(lambda: self.tv.cut_here())
        self.leave_btn = tl.tool_button("hide", "")
        self.leave_btn.clicked.connect(self.tv.leave_out)
        self.del_btn = tl.tool_button("delete", "")
        self.del_btn.clicked.connect(self.tv.delete_selected)
        self.undo_btn = tl.tool_button("undo", "")
        self.undo_btn.clicked.connect(self.tv.undo)
        self.redo_btn = tl.tool_button("redo", "")
        self.redo_btn.clicked.connect(self.tv.redo)
        self.zoom_out_btn = tl.tool_button("zoom_out", "")
        self.zoom_out_btn.clicked.connect(lambda: self.tv.zoom_by(1 / 1.5))
        self.fit_btn = tl.tool_button("fit", "")
        self.fit_btn.clicked.connect(self.tv.fit)
        self.zoom_in_btn = tl.tool_button("zoom_in", "")
        self.zoom_in_btn.clicked.connect(lambda: self.tv.zoom_by(1.5))
        # (in the smallest window all of it fits with the words folded away and − and + hidden: the timeline still
        # zooms with Ctrl+wheel, its zoom bar and Fit)
        for w in (self.snap_btn, self.marker_btn):
            bl.addWidget(w)
        bl.addSpacing(6)
        for w in (self.cut_btn, self.leave_btn, self.del_btn):
            bl.addWidget(w)
        bl.addSpacing(6)
        for w in (self.undo_btn, self.redo_btn):
            bl.addWidget(w)
        bl.addStretch(1)
        for w in (self.zoom_out_btn, self.fit_btn, self.zoom_in_btn):
            bl.addWidget(w)
        bl.addSpacing(8)
        bl.addWidget(self.mixer.hear)
        bl.addWidget(self.mixer.music_btn)
        bl.addWidget(self.mixer.sound_btn)
        bl.addWidget(self.mixer.reset_btn)
        # − and + hidden only once the words are folded away (Qt runs the filter set last first)
        self._bar_drop = DropWhenNarrow(bar, [(self.zoom_out_btn, self.zoom_in_btn)])
        self._bar_fit = WordsWhenRoom(bar, (self.mixer.hear, self.mixer.music_btn, self.mixer.sound_btn,
                                            self.mixer.reset_btn))
        self.timeline =tl.TimelinePanel(self.tv, settings, self.mixer, bar)
        self.timeline.setMinimumHeight(tl.RULER_H + tl.VIDEO_H + tl.ZOOM_H + 38 + 20)
        self.split.addWidget(self.timeline)
        self.split.setStretchFactor(0, 3)
        self.split.setStretchFactor(1, 2)
        self.split.splitterMoved.connect(lambda *_: settings.set("editor_split", self.split.sizes()))
        sizes = settings["editor_split"]
        if isinstance(sizes, list) and len(sizes) == 2 and all(isinstance(v, int) and v > 0 for v in sizes):
            self.split.setSizes(sizes)
        else:
            self.split.setSizes([560, 330])
        self._sound_apply = QTimer(self, singleShot=True, interval=60, timeout=self._sound_changed)
        self._meters = QTimer(self, interval=33, timeout=lambda: self.view and self.mixer.show_at(self.view.time, True))
        self._auto_heard = False        # "What you hear" was chosen for you, when a track changed

        # the inspector
        ins = QWidget()
        ins.setObjectName("inspector")
        ins.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        ins.setFixedWidth(INSPECTOR_W)
        outer = QVBoxLayout(ins)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        # the choices scroll when the window is short; saving stays in sight at the bottom
        scroll = QScrollArea()
        scroll.setObjectName("inspectorScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("inspectorBody")
        # never wider than the panel: something too wide for it (a long word in another language) is then cut alone,
        # instead of the whole panel growing past its right edge, out of reach, as it did
        inner.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        il = QVBoxLayout(inner)
        il.setContentsMargins(16, 14, 16, 10)
        il.setSpacing(10)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)
        outer.addWidget(hline())                    # where the choices end and saving begins (they scroll under it)
        foot = QVBoxLayout()
        foot.setContentsMargins(16, 12, 16, 16)
        foot.setSpacing(10)
        outer.addLayout(foot)
        self._resets: list = []                 # each option's ↻ (EditorExtras._reset_btn), with its test
        self._built = False
        self._head(il, tr("Part to save"),
                   lambda: not self._moving() or (self.seq.is_whole() and not self.seq.has_range()),
                   lambda: self._moving() and self.tv.start_over())
        self.range_text = QLabel("")
        self.range_text.setFont(look.tabular("Body"))
        il.addWidget(self.range_text)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.in_btn = button(tr("Mark In"), None)
        self.in_btn.clicked.connect(self.set_in)
        self.out_btn = button(tr("Mark Out"), None)
        self.out_btn.clicked.connect(self.set_out)
        for b in (self.in_btn, self.out_btn):              # half the row each, whatever the words
            b.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            row.addWidget(b, 1)
        il.addLayout(row)
        self._build_parts(il)
        il.addWidget(hline())
        self._head(il, tr("How it's saved"), lambda: self.preset == "copy", lambda: self._pick("copy"))
        self.options: dict[str, OptionCard] = {}
        for key, (title, text) in exporter.PRESETS.items():
            c = OptionCard(key, title, text)
            c.picked.connect(self._pick)
            self.options[key] = c
            il.addWidget(c)
        # for sharing: where it's going, and a size of your own
        self.target = Combo()
        self.target.setAccessibleName(tr("Where it's going"))
        for t in exporter.TARGETS:
            self.target.addItem(t.name, t.key)
        self.target.activated.connect(lambda _: self._choice("export_target", self.target.currentData()))
        self.custom_mb = QSpinBox()
        self.custom_mb.setRange(1, 4000)
        self.custom_mb.setSuffix(tr(" MB"))
        self.custom_mb.setPrefix(tr("Under "))
        self.custom_mb.setAccessibleName(tr("Size limit, in megabytes"))
        self.custom_mb.setKeyboardTracking(False)
        self.custom_mb.valueChanged.connect(lambda v: self._choice("export_mb", int(v)))
        self.target_row = self._resettable(self._bare_row(self.target), tr("Where it's going"),
                                           lambda: self._setting_default("export_target"),
                                           lambda: self._reset_setting("export_target", self.target))
        self.custom_mb_row = self._resettable(self._bare_row(self.custom_mb), tr("Size limit"),
                                              lambda: self._setting_default("export_mb"),
                                              lambda: self._reset_setting("export_mb", self.custom_mb))
        self.options["share"].extra.addWidget(self.target_row)
        self.options["share"].extra.addWidget(self.custom_mb_row)
        # GIF: its width and frame rate
        grow = QHBoxLayout()
        grow.setSpacing(6)
        self.gif_width = Combo()
        self.gif_width.setAccessibleName(tr("GIF width"))
        for w, text in exporter.GIF_WIDTHS:
            self.gif_width.addItem(text, w)
        self.gif_width.activated.connect(lambda _: self._choice("gif_width", self.gif_width.currentData()))
        self.gif_fps = Combo()
        self.gif_fps.setAccessibleName(tr("GIF frames a second"))
        for f, text in exporter.GIF_FPS:
            self.gif_fps.addItem(text, f)
        self.gif_fps.activated.connect(lambda _: self._choice("gif_fps", self.gif_fps.currentData()))
        grow.addWidget(self.gif_width, 1)
        grow.addWidget(self.gif_fps, 1)
        self.gif_row = QWidget()
        grow.setContentsMargins(0, 0, 0, 0)
        self.gif_row.setLayout(grow)
        self._resettable(self.gif_row, tr("GIF size and frames"),
                         lambda: self._setting_default("gif_width") and self._setting_default("gif_fps"),
                         lambda: (self._reset_setting("gif_width", self.gif_width),
                                  self._reset_setting("gif_fps", self.gif_fps)))
        self.options["gif"].extra.addWidget(self.gif_row)
        self.audio_fmt = Combo()
        self.audio_fmt.setAccessibleName(tr("Sound format"))
        for k, text in exporter.AUDIO_FORMATS:
            self.audio_fmt.addItem(text, k)
        self.audio_fmt.activated.connect(lambda _: self._choice("export_audio_format", self.audio_fmt.currentData()))
        self.audio_fmt_row = self._resettable(self._bare_row(self.audio_fmt), tr("Sound format"),
                                              lambda: self._setting_default("export_audio_format"),
                                              lambda: self._reset_setting("export_audio_format", self.audio_fmt))
        self.options["audio"].extra.addWidget(self.audio_fmt_row)
        self.hint = theme.label("", "Caption")
        self.hint.setWordWrap(True)
        il.addWidget(self.hint)
        # the picture: as it is or upright, and how fast
        il.addWidget(hline())
        il.addWidget(theme.label(tr("Picture"), "Strong"))
        self.picture_note = theme.label("", "Caption", "dim")
        self.picture_note.setWordWrap(True)
        il.addWidget(self.picture_note)
        self._build_looks(il)
        self.shape = Combo()
        self.shape.setAccessibleName(tr("Shape"))
        self.shape.setToolTip(tr("Upright for TikTok, Shorts and Reels; square or 4:5 for Instagram's feed"))
        for k, text in edits.SHAPES:
            self.shape.addItem(text, k)
        self.shape.activated.connect(lambda _: self._choice("export_shape", self.shape.currentData() or "keep"))
        self.fill = Combo()
        self.fill.setAccessibleName(tr("Fill the shape"))
        self.fill.setToolTip(tr("How the picture fills the shape: cropped to it, with blurred or black sides, or two "
                                "parts of it one above the other (a game and a camera)"))
        for k, text in edits.FILLS:
            self.fill.addItem(text, k)
        self.fill.activated.connect(lambda _: self._choice("export_fill", self.fill.currentData() or "crop"))
        self.crop_pos = QSlider(Qt.Orientation.Horizontal)
        self.crop_pos.setRange(0, 100)
        self.crop_pos.setValue(50)
        self.crop_pos.setAccessibleName(tr("Which part is kept, from the left to the right"))
        self.crop_pos.setToolTip(tr("Which part of the picture is kept: drag to the left or the right"))
        self.crop_pos.valueChanged.connect(lambda _: (self._crop_preview(), self._update_hint()))
        self.speed = Combo()
        self.speed.setAccessibleName(tr("Speed"))
        for v, text in exporter.SPEEDS:
            self.speed.addItem(text, v)
        self.speed.activated.connect(lambda _: self._choice("export_speed", float(self.speed.currentData())))
        self.picture_rows = []
        for label, w, is_default, reset in (
                (tr("Shape"), self.shape, lambda: self._setting_default("export_shape"),
                 lambda: self._reset_setting("export_shape", self.shape)),
                (tr("Fill"), self.fill, lambda: self._setting_default("export_fill"),
                 lambda: self._reset_setting("export_fill", self.fill)),
                (tr("Part"), self.crop_pos, lambda: self.crop_pos.value() == 50, lambda: self.crop_pos.setValue(50)),
                (tr("Speed"), self.speed, lambda: self._setting_default("export_speed"),
                 lambda: self._reset_setting("export_speed", self.speed))):
            box = QWidget()
            row = QHBoxLayout(box)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            lab = theme.label(label, "Body", "dim")
            lab.setFixedWidth(LABEL_W)
            row.addWidget(lab)
            row.addWidget(w, 1)
            self._resettable(box, label, is_default, reset)
            il.addWidget(box)
            self.picture_rows.append(box)
        self.fill_row, self.part_row = self.picture_rows[1], self.picture_rows[2]
        self._shape_over = None                 # a shape saved too, while its save is put together
        self.also_boxes: dict[str, WrapCheck] = {}
        self.also_row = QWidget()
        arow = QHBoxLayout(self.also_row)
        arow.setContentsMargins(0, 0, 0, 0)
        arow.setSpacing(8)
        alab = theme.label(tr("Also save"), "Body", "dim")
        alab.setFixedWidth(LABEL_W)
        alab.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        arow.addWidget(alab, 0, Qt.AlignmentFlag.AlignTop)
        acol = QVBoxLayout()
        acol.setSpacing(4)
        for k, text in edits.SHAPES:
            cb = WrapCheck(text)
            cb.setToolTip(tr("Saved too, in this shape, as a file of its own beside the one you save"))
            cb.toggled.connect(lambda _on: (self._resets_ui(), self._update_hint()))
            self.also_boxes[k] = cb
            acol.addWidget(cb)
        arow.addLayout(acol, 1)
        self._resettable(self.also_row, tr("Also save"), lambda: not any(c.isChecked() for c in self.also_boxes.values()),
                         lambda: [c.setChecked(False) for c in self.also_boxes.values()])
        il.addWidget(self.also_row)
        self._build_split(il, il.indexOf(self.part_row))
        # the upright crop can follow the action instead of staying put
        self.follow_box = WrapCheck(tr("Follow the action"))
        self.follow_box.setToolTip(tr("The upright crop moves across to where things happen, gliding, not jumping"))
        self.follow_box.toggled.connect(self._follow_toggled)
        self.follow_text = theme.label("", "Caption", "dim")         # under it: the panel is narrow
        self.follow_text.setWordWrap(True)
        self.follow_text.hide()
        fb = QWidget()
        fl = QVBoxLayout(fb)
        fl.setContentsMargins(LABEL_W + 8, 0, 0, 0)
        fl.setSpacing(2)
        frow = QHBoxLayout()
        frow.setSpacing(8)
        frow.addWidget(self.follow_box, 1)
        frow.addWidget(self._reset_btn(tr("Follow the action"), lambda: not self.follow_box.isChecked(),
                                       lambda: self.follow_box.setChecked(False)))
        fl.addLayout(frow)
        fl.addWidget(self.follow_text)
        self.follow_row = fb
        il.insertWidget(il.indexOf(self.part_row) + 1, fb)
        self.follow_rec: list = []              # where the crop goes, in the recording's time (follow.crop_path)
        self._follow_for = ""                   # the file that path is for (or being found for)
        self._pic_moves = False
        self._build_picture(il)
        il.addWidget(hline())
        il.addWidget(theme.label(tr("Sound"), "Strong"))
        srow = QHBoxLayout()
        srow.setSpacing(8)
        slab = theme.label(tr("Tracks"), "Body", "dim")
        slab.setFixedWidth(LABEL_W)
        srow.addWidget(slab)
        self.sound = Combo()
        self.sound.setAccessibleName(tr("Sound saved"))
        self.sound.setToolTip(tr("Which sound goes into the saved file"))
        self.sound.currentIndexChanged.connect(lambda _: self._mix_changed())
        self.sound.activated.connect(lambda _: setattr(self, "_auto_heard", False))
        srow.addWidget(self.sound, 1)
        srow.addWidget(self._reset_btn(tr("Tracks"), lambda: self.sound.currentData() in (None, "all") or self._auto_heard,
                                       self._reset_sound_choice))
        il.addLayout(srow)
        self.mix_note = theme.label("", "Caption")
        self.mix_note.setWordWrap(True)
        il.addWidget(self.mix_note)
        self._build_sound(il)
        il.addWidget(hline())
        self._build_captions(il)
        il.addStretch(1)
        il.addWidget(hline())
        self.about = theme.label("", "Caption", "dim")
        self.about.setWordWrap(True)
        self.about.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        il.addWidget(self.about)
        # saving: progress, result
        self.status = QWidget()
        st = QVBoxLayout(self.status)
        st.setContentsMargins(0, 0, 0, 0)
        st.setSpacing(6)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        self.status_text = theme.label("", "Caption")
        self.status_text.setWordWrap(True)
        res = QHBoxLayout()
        res.setSpacing(6)
        self.res_show = button(tr("Show"), "ghost", "folder")
        self.res_show.clicked.connect(lambda: self._last_saved and show_in_folder(self._last_saved))
        self.res_copy = button(tr("Copy"), "ghost", "copy")
        self.res_copy.clicked.connect(lambda: self._last_saved and (copy_file([self._last_saved]),
                                                                    self.notify(tr("Copied. Paste it in a chat or a folder."), "good")))
        self.res_open = button(tr("Open"), "ghost", "play")
        self.res_open.clicked.connect(lambda: self._last_saved and self.load(self._last_saved))
        res.addWidget(self.res_open)
        res.addWidget(self.res_show)
        res.addWidget(self.res_copy)
        res.addStretch(1)
        st.addWidget(self.bar)
        st.addWidget(self.status_text)
        st.addLayout(res)
        self.res_row = [self.res_show, self.res_copy, self.res_open]
        self.status.hide()
        foot.addWidget(self.status)
        rrow = QHBoxLayout()
        self.reset_all_btn = button(tr("Reset everything"), "link")
        self.reset_all_btn.setToolTip(tr("Every option and change back to how it starts: the whole clip, every track "
                                         "as recorded, no music or captions. Undo brings it all back."))
        self.reset_all_btn.clicked.connect(self.reset_everything)
        self.reset_all_btn.setEnabled(False)
        rrow.addWidget(self.reset_all_btn)
        rrow.addStretch(1)
        foot.addLayout(rrow)
        brow = QHBoxLayout()
        brow.setSpacing(6)
        self.cancel_btn = button(tr("Cancel"))
        self.cancel_btn.clicked.connect(self.exporter.cancel)
        self.cancel_btn.hide()
        self.save_as_btn = button(tr("Save as…"))
        self.save_as_btn.clicked.connect(self.save_as)
        self.save_btn = accent_button(tr("Save"))
        self.save_btn.clicked.connect(self.save)
        for b in (self.cancel_btn, self.save_as_btn, self.save_btn):      # half the row each, whatever the words
            b.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            brow.addWidget(b, 1)
        foot.addLayout(brow)
        self._replacing = None                  # Save over the clip: (the clip, where it ends up) while it's saved
        self._save_why = ""                     # why Save can't put this in the clip's place, when it can't
        body.addWidget(ins)
        self.inspector = ins
        for c in ins.findChildren(QComboBox):           # a long choice shortened in its box, never the panel widened
            c.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            c.setMinimumContentsLength(6)

        self.preset = "copy"
        self._load_choices()
        self._pick(settings["export_preset"] if settings["export_preset"] in exporter.PRESETS else "copy")
        ed = self._editing
        self.keys = Bindings(settings, self, {
            "key_play": self._toggle,
            "key_play_only": lambda: self._shuttle_key(1),
            "key_pause": lambda: self._shuttle_key(0),
            "key_shuttle_back": lambda: self._shuttle_key(-1),
            "key_frame_back": lambda: self._step(-1), "key_frame_on": lambda: self._step(1),
            "key_second_back": lambda: self._frames(-5), "key_second_on": lambda: self._frames(5),
            "key_five_back": lambda: self._jump(-5), "key_five_on": lambda: self._jump(5),
            "key_to_start": lambda: self._seek(0.0), "key_to_end": lambda: self._seek(self.seq.length),
            "key_prev_edit": lambda: self._seek_to(self.tv.edit_near(False)),
            "key_next_edit": lambda: self._seek_to(self.tv.edit_near(True)),
            "key_set_in": self.set_in, "key_set_out": self.set_out,
            "key_go_in": self._go_in, "key_go_out": self._go_out,
            "key_clear_marks": ed(self.tv.clear_marks), "key_mark_piece": ed(self.tv.mark_piece),
            "key_split": ed(lambda: self.tv.cut_here()), "key_ripple_delete": ed(self.tv.delete_selected),
            "key_drop_part": ed(self.tv.leave_out),
            "key_trim_start": ed(lambda: self.tv.trim_to_playhead(True)),
            "key_trim_end": ed(lambda: self.tv.trim_to_playhead(False)),
            "key_extract": ed(self.tv.extract),
            "key_select_piece": ed(self.tv.select_at_playhead), "key_select_all": ed(self.tv.select_all),
            "key_deselect": ed(lambda: self.tv.select([])),
            "key_undo": ed(self.tv.undo), "key_redo": ed(self.tv.redo),
            "key_add_marker": ed(self.add_marker),
            "key_next_marker": lambda: self._seek_to(self.tv.marker_near(True)),
            "key_prev_marker": lambda: self._seek_to(self.tv.marker_near(False)),
            "key_snap": ed(self.snap_btn.toggle),
            "key_zoom_in": ed(lambda: self.tv.zoom_by(1.5)), "key_zoom_out": ed(lambda: self.tv.zoom_by(1 / 1.5)),
            "key_zoom_fit": ed(self.tv.fit),
            **{setting: ed(lambda k=key: self.tv.set_tool(k)) for key, _n, setting, *_ in tl.TOOLS},
            "key_save_frame": self.save_frame, "key_save_part": self.save, "key_save_as": self.save_as,
            "key_close": self._escape,
            "key_full_screen": lambda: self.set_full(not self.full),
            "key_editor_rename": self._rename, "key_editor_copy": self._copy,
            "key_editor_delete": self._delete_key})
        settings.changed.connect(lambda k: k in self.keys.shortcuts and self._key_tips())
        self._key_tips()
        self._built = True
        self._resets_ui()

    def _key_tips(self):
        """Tooltips with the keys chosen in Settings."""
        t = lambda key: hotkeys.tip(self.s, key)   # noqa: E731
        for w, text, key in (
                (self.back_btn, tr("Back to all clips"), "key_close"),
                (self.rename_btn, tr("Rename"), "key_editor_rename"),
                (self.copy_btn, tr("Copy the file, to paste in a chat or folder"), "key_editor_copy"),
                (self.delete_btn, tr("Delete the clip"), "key_editor_delete"),
                (self.prev_btn, tr("One frame back"), "key_frame_back"),
                (self.next_btn, tr("One frame on"), "key_frame_on"),
                (self.in_btn, tr("Mark In: the part saved starts at the playhead"), "key_set_in"),
                (self.out_btn, tr("Mark Out: the part saved ends with the frame at the playhead"), "key_set_out"),
                (self.in_mark_btn, tr("Mark In"), "key_set_in"),
                (self.out_mark_btn, tr("Mark Out"), "key_set_out"),
                (self.go_in_btn, tr("Go to In"), "key_go_in"),
                (self.go_out_btn, tr("Go to Out"), "key_go_out"),
                (self.extract_btn, tr("Extract: take out what's between In and Out; the rest moves up"), "key_extract"),
                (self.snap_btn, tr("Snapping: drags stop at cuts, the playhead, In, Out and markers"), "key_snap"),
                (self.marker_btn, tr("Add a marker at the playhead"), "key_add_marker"),
                (self.cut_btn, tr("Cut every track at the playhead"), "key_split"),
                (self.leave_btn, tr("Leave out the pieces selected (or the one at the playhead), or keep them again: "
                                 "they stay in sight, but aren't played or saved"), "key_drop_part"),
                (self.del_btn, tr("Delete the pieces selected; the rest moves up"), "key_ripple_delete"),
                (self.zoom_out_btn, tr("Zoom out"), "key_zoom_out"),
                (self.fit_btn, tr("Zoom to fit the whole timeline"), "key_zoom_fit"),
                (self.zoom_in_btn, tr("Zoom in"), "key_zoom_in"),
                (self.clear_btn, tr("In and Out taken away: the whole timeline is saved"), "key_clear_marks"),
                (self.save_btn, tr("Save over the clip: it becomes what you see here. The old one goes to the "
                                   "Recycle Bin."), "key_save_part"),
                (self.save_as_btn, tr("Save as a new file, where you choose; the clip stays as it is"), "key_save_as"),
                (self.full_btn, tr("Full screen: just the picture, as big as the screen"), "key_full_screen")):
            w.setToolTip(theme.tip(text, t(key)))
        self.frame_save_act.setText(tr("Save this frame as a picture") + (f"\t{t('key_save_frame')}"
                                                                      if t("key_save_frame") else ""))
        self.timeline.tools.tips()
        self._history_ui()
        self._paused(self.view.paused if self.view else True)

    def _history_ui(self):
        h = self.tv.history
        u, r = h.undo_name(), h.redo_name()
        self.undo_btn.setEnabled(bool(u))
        self.redo_btn.setEnabled(bool(r))
        self.undo_btn.setToolTip(theme.tip(tr("Undo: {lower}", lower=u.lower()) if u else tr("Nothing to undo"),
                                           hotkeys.tip(self.s, "key_undo")))
        self.redo_btn.setToolTip(theme.tip(tr("Redo: {lower}", lower=r.lower()) if r else tr("Nothing to redo"),
                                           hotkeys.tip(self.s, "key_redo")))

    def _escape(self):
        """Esc: full screen ends first; then what's under way stops (a drag, the pieces selected, another tool); then
        back to the clips."""
        if self.full:
            self.set_full(False)
            return
        tv = self.tv
        if tv.drag:
            d, tv.drag = tv.drag, None
            if "before" in d:
                tv.restore(d["before"])
            tv.guide = None
            tv.bump()
            return
        if self._shuttle:
            self._shuttle_key(0)
            return
        if tv.sel:
            tv.select([])
            return
        if tv.tool != "select":
            tv.set_tool("select")
            return
        self.close_clip()

    def _delete_key(self):
        """Del: the pieces selected, if any (the rest moves up); else the clip itself (to the Recycle Bin)."""
        if self.item is None:
            return
        if self.tv.sel and self._moving():
            self.tv.delete_selected()
        else:
            self.deleteRequested.emit(self.item.path)

    # ---------------------------------------------------------------- opening a file
    def _ensure_view(self):
        if self.view is None:
            from .player import VideoView
            self.view = VideoView()
            self.view.timeChanged.connect(self._time)
            self.view.durationChanged.connect(self._duration)
            self.view.pauseChanged.connect(self._paused)
            self.view.failed.connect(lambda msg: self.notify(tr("This file can't be played: {msg}", msg=msg), "bad"))
            self.view.clicked.connect(self._toggle)
            self.view.doubleClicked.connect(self._double_click)
            self.view.loaded.connect(lambda: (self._extras_loaded(), self._sound_changed()))
            self.stage_lay.addWidget(self.view)
            lay = QVBoxLayout(self.view)
            lay.addWidget(self.audio_badge)
            self.audio_badge.hide()
            from .editor_overlay import PictureOverlay
            self.pic_overlay = PictureOverlay(self.view)
            self.pic_overlay.boxes = self.hide_boxes
            self.pic_overlay.changed.connect(self._overlay_changed)
            self.pic_overlay.chosen.connect(self._overlay_chosen)
            self._overlay_mode = next((k for k, f in (("crop", self.crop_fold), ("hide", self.hide_fold),
                                                      ("text", self.text_fold), ("pics", self.pics_fold))
                                       if f.is_open), "")
            self.pic_overlay.show()

    def load(self, path: str):
        item = self.library.get(path)
        if item is None:
            self.notify(tr("That file isn't there any more."), "warn")
            return
        self._flush_timeline()
        path = item.path
        self.copies.only(path)
        self.item = item
        self._ensure_view()
        self.title.setText(item.title)
        self.sub.setText(f"{kind_name(item)}  ·  {item.when_text()}  ·  {size_text(item.size)}")
        self.star_btn.blockSignals(True)
        self.star_btn.setChecked(item.starred)
        theme.set_button_icon(self.star_btn, "star_fill" if item.starred else "star", "accent" if item.starred else "auto")
        self.star_btn.blockSignals(False)
        picture = item.kind != "audio"
        moving = item.kind != "screenshot"
        self.transport.setVisible(moving)
        self.timeline.setVisible(moving)
        for w in (self.in_btn, self.out_btn, self.save_btn, self.save_as_btn, self.sound, self.mix_note, self.hint,
                  self.range_text):
            w.setEnabled(moving)
        for c in self.options.values():
            c.setVisible(moving)
        self.audio_badge.setVisible(not picture)
        if not picture:
            self.audio_badge.setPixmap(theme.icon("mic", "dim").pixmap(64, 64))
        # the timeline: the whole clip, or as it was left (kept in the clip's notes)
        self._shuttle_reset()
        self.tv.reset(item.duration if moving else 0.0, float(item.fps or 0) or 60.0, picture,
                      [float(m) for m in item.markers or []])
        self._pending_tl = None
        saved = lib.read_meta(path).get("timeline") if moving else None
        if saved and not self.seq.load(saved):
            self._pending_tl = saved            # its length isn't known yet: when the player knows it
        self.tv.fit()
        self.timeline.set_picture(picture)
        self.tracks = edit_titles(item)
        self._music_aid = None
        self._fill_tracks(item)
        self._extras_load(item)
        self.frame_btn.setEnabled(picture and moving)
        self.status.hide()
        self._about(item)
        self._reload_player(0.0, paused=True)
        self.view.set_volume(self.volume.value())
        self.crop_pos.blockSignals(True)
        self.crop_pos.setValue(50)
        self.crop_pos.blockSignals(False)
        self.follow_box.blockSignals(True)
        self.follow_box.setChecked(False)
        self.follow_box.blockSignals(False)
        self._follow_for, self.follow_rec = "", []
        self._follow_say("")
        self._picture_state()
        self._timeline_ui()
        if moving:
            threading.Thread(target=self._pictures, args=(path, item.duration, picture), daemon=True).start()

    def _pictures(self, path: str, dur: float, picture: bool):
        """Pictures for V1 and the tracks' shapes, made away from the window."""
        strip = exporter.filmstrip(path, dur) if picture and dur else ("", 0, 0, 0.0)

        def show_strip():
            if self.item and self.item.path == path and strip[0]:
                tv = self.tv
                tv.strip = QPixmap(strip[0])
                tv.strip_cols, tv.strip_n, tv.strip_each = strip[1], strip[2], strip[3]
                tv.bump()
        self._ready.emit(show_strip)
        n = len(self.tracks) if self.item and self.item.path == path else 0
        if n >= 1:
            levels = exporter.track_levels(path, n, dur)
            self._ready.emit(lambda: self.item and self.item.path == path and self.mixer.set_levels(levels))

    def _fill_tracks(self, item):
        titles = self.tracks
        self._auto_heard = False
        self.mixer.load(item, titles)
        self.sound.blockSignals(True)
        self.sound.clear()
        if len(titles) > 1:
            self.sound.addItem(tr("Every track"), "all")
            self.sound.addItem(tr("What you hear"), "heard")
            for i, t in enumerate(titles):
                self.sound.addItem(tr("{track} only", track=t), f"t:{i}")
        else:
            self.sound.addItem(tr("With sound"), "all")
        self.sound.addItem(tr("No sound"), "none")
        self.sound.blockSignals(False)
        self._picture_state()
        self._mix_changed()

    def _sound_value(self) -> str:
        v = self.sound.currentData() or "all"
        return self.mixer.sound_key() if v == "heard" else v

    def _sound_changed(self):
        """A track turned up, down, on, off or heard alone: played so, and (unless another choice was made) saved so."""
        if self.view is not None and self.item is not None:
            aid, graph = self.mixer.playback(self._music_aid, self.seq.out_t, self.seq.map_parts, self._sound_aids,
                                             (lambda t: self.seq.from_out(t)) if self.seq.pieces else None) \
                if self.tracks or self.mixer.sounds else (1, "")
            self.view.set_sound(aid, graph)
            if self.view.paused:
                self.mixer.show_at(self.view.time, False)
        default = self.mixer.level_default()
        cur = self.sound.currentData()
        if not default and cur == "all" and self.sound.findData("heard") >= 0:
            self.sound.setCurrentIndex(self.sound.findData("heard"))
            self._auto_heard = True
        elif default and cur == "heard" and self._auto_heard:
            self.sound.setCurrentIndex(self.sound.findData("all"))
            self._auto_heard = False
        self._mix_changed()

    def _mix_changed(self):
        """Under the sound choice: what it saves."""
        v = self.sound.currentData()
        text, role = "", "dim"
        audio = self.preset == "audio"
        if v == "heard":
            what = self.mixer.describe()
            if not what:
                text, role = tr("Nothing is heard: switch a track on in Sound, under the timeline."), "bad"
            else:
                text = tr("{what}, mixed into one track.", what=what) if " and " in what else tr("{what}, as you hear it.", what=what)
        elif v == "all" and self.item and len(self.tracks) > 1:
            text = tr("Each track in a file of its own.") if audio else tr("Every track, each on its own.")
            if self.mixer.export_fx(False):
                text += tr(" The changes made in a track are in it.")
            if not self.mixer.level_default():
                text += tr(" Volumes and tracks switched off aren't: choose What you hear for those.")
            if self.mixer.edit_music() is not None:
                text += (tr(" The music isn't in these files: choose What you hear to have it.") if audio
                         else tr(" The music as a track of its own."))
        elif v == "none" and audio:
            text, role = tr("Sound only needs some sound: choose what to keep."), "warn"
        self.mix_note.setText(text)
        self.mix_note.setVisible(bool(text))
        self.mix_note.setProperty("role", role)
        self.mix_note.style().unpolish(self.mix_note)
        self.mix_note.style().polish(self.mix_note)
        self._update_hint()

    def _about(self, item):
        lines = []
        if item.width:
            lines.append(f"{item.width} × {item.height}")
        if item.kind != "screenshot" and item.duration:
            lines.append(tr("{length} long", length=clock(item.duration)))
        if item.tracks:
            lines.append(trn("{n} sound track: {names}", "{n} sound tracks: {names}", len(item.tracks),
                             names=", ".join(i18n.name(t) for t in item.tracks)))
        lines.append(size_text(item.size))
        lines.append(time.strftime(tr("Saved %d %B %Y, %H:%M"), time.localtime(item.created)).replace(" 0", " "))
        lines.append(os.path.normpath(item.path))
        self.about.setText("\n".join(lines))

    def set_full(self, on: bool):
        """Full screen: the picture alone, as big as the screen, so a clip recorded at the screen's size shows pixel
        for pixel. The keys work as before; Esc, the key again or a double click on the picture goes back, with the
        timeline and the panels as they were."""
        on = bool(on) and self.view is not None and self.isVisible()
        if on == self.full:
            return
        self.full = on
        if on:
            self._split_before = self.split.sizes()
        for w in (self.strip, self.inspector, self.timeline, self.transport):
            w.setVisible(not on)
        self.monitor_lay.setContentsMargins(*((0, 0, 0, 0) if on else (16, 12, 16, 4)))
        self.stage.setStyleSheet("QFrame { background: #000000; border-radius: %dpx; }" % (0 if on else 8))
        self.fullScreenWanted.emit(on)
        if not on and getattr(self, "_split_before", None):    # once the window has its size again
            sizes = self._split_before
            self.split.setSizes(sizes)
            QTimer.singleShot(0, lambda: self.split.setSizes(sizes))
        if on:
            self.setFocus()                     # the editor's keys: whatever had the focus is hidden now
            keys = hotkeys.tip(self.s, "key_full_screen")
            self.notify(tr("Esc or {keys}: back to the editor", keys=keys) if keys else tr("Esc: back to the editor"),
                        "info")

    def hideEvent(self, e):
        """The editor put away some other way (its clip deleted, another clip opened): full screen ends with it. Not
        when the whole window goes (minimized, or to the tray: closing ends full screen first)."""
        if self.full and not e.spontaneous() and self.window().isVisible():
            self.set_full(False)
        super().hideEvent(e)

    def _double_click(self):
        """A double click on the picture: full screen on or off. Its first click played or paused; that's undone."""
        self._toggle()
        self.set_full(not self.full)

    def close_clip(self):
        self.set_full(False)
        self._shuttle_reset()
        if self.view:
            self.view.set_paused(True)
        self._flush_timeline()
        self.back.emit()

    def unload(self):
        self._flush_timeline()
        self.copies.only(None)
        if self.view:
            self.view.unload()
        self.item = None

    # ---------------------------------------------------------------- the timeline
    def _moving(self) -> bool:
        """A clip with a timeline (not a screenshot) is open."""
        return self.item is not None and self.item.kind != "screenshot" and bool(self.seq.pieces)

    def _editing(self, fn):
        """A key for the timeline: it works only while a clip with one is open."""
        return lambda: self._moving() and fn()

    def _reload_player(self, at: float, paused: bool):
        """The player plays the timeline: the file itself while it's untouched, else its pieces one after another
        (its time is the timeline's)."""
        it = self.item
        if it is None or self.view is None:
            return
        self._skip_to = None
        if it.kind == "screenshot" or not self.seq.pieces or self.seq.is_plain():
            self._played = None
            self.view.load(it.path, at, paused=paused)
        else:
            self._played = self._segments()
            self.view.load(it.path, at, paused=paused, pieces=self._played)

    def _segments(self) -> list:
        """What the player plays for the timeline: each piece as (file, start, length) in order; a piece played
        another way (slowed, backwards, a still) from its copy made so, or, until that's ready, as recorded, as long."""
        it = self.item
        out = []
        info = {"tracks": list(self.tracks), "width": it.width, "height": it.height, "fps": it.fps or self.tv.fps,
                "hdr": bool(it.hdr), "duration": self.seq.duration}
        for p in self.seq.played():
            if p.plain:
                out.append((it.path, p[0], p[1] - p[0]))
                continue
            n = p.out_len
            got = self.copies.get(it.path, p, info)
            if got:
                out.append((got, 0.0, n))
            else:
                out.append((it.path, max(0.0, min(p[0], self.seq.duration - n)), n))
        return out

    def _copy_made(self, src: str):
        """A piece's copy is ready: played from it."""
        if self.item is not None and self.item.path == src:
            self._sync_player()

    def _sync_player(self):
        """After a change: the player given the new pieces, if what it plays changed."""
        if self.item is None or self.view is None:
            return
        want = None if not self.seq.pieces or self.seq.is_plain() else self._segments()
        if want != self._played:
            at = max(0.0, min(self.tv.pos, self.seq.length - 0.5 / max(1.0, self.tv.fps)))
            self._reload_player(at, paused=self.view.paused)

    def _timeline_edited(self, what: str = ""):
        """A change made in the timeline (or undone): played, shown and kept so."""
        self._sync_player()
        self._timeline_ui()
        self._save_tl.start()

    def _timeline_ui(self):
        """What's said about the timeline, and what's shown and heard with it."""
        seq, fps = self.seq, self.tv.fps
        if self._moving():
            self.range_text.setText(f"{sq.timecode(seq.inn, fps)}  \u2192  {sq.timecode(seq.out_t, fps)}")
            self.length_label.setText(sq.timecode(seq.out_length(), fps))
        else:
            self.range_text.setText("")
            self.length_label.setText("")
        self._parts_ui()
        m = self.mixer.music
        at = seq.from_out(m.start) if m is not None and seq.pieces else None
        self.mixer.music_at = at if at is not None else seq.inn
        self._sound_apply.start()
        self._caps_preview()
        self._preview_text(self.tv.pos)
        self.smooth_row.setVisible(self.preset not in ("copy", "audio") and self._slowed())
        self._update_hint()
        self._history_ui()

    def _store_timeline(self):
        """The timeline kept in the clip's notes, for the next time it's opened (taken out when it's untouched)."""
        it = self.item
        if it is None or it.kind == "screenshot" or not self.seq.pieces:
            return
        data = self.seq.save()
        if data is None and "timeline" not in lib.read_meta(it.path):
            return
        lib.write_meta(it.path, timeline=data)

    def _flush_timeline(self):
        if self._save_tl.isActive():
            self._save_tl.stop()
            self._store_timeline()

    def add_marker(self):
        """M: a marker at the playhead, kept with the clip (in the recording's time: it stays on its moment)."""
        it = self.item
        if it is None or not self._moving():
            return
        i, src = self.seq.src_at(self.tv.pos)
        if i < 0:
            return
        marks = [float(m) for m in it.markers or []]
        if any(abs(m - src) < 0.5 / max(1.0, self.tv.fps) + 1e-3 for m in marks):
            self.notify(tr("There's a marker here already."), "dim")
            return
        marks = sorted(marks + [round(src, 3)])
        if not lib.write_meta(it.path, markers=marks):
            self.notify(tr("The marker couldn't be kept: is the clip's folder read-only?"), "bad")
            return
        it.markers = marks
        self.tv.markers = marks
        self.tv.bump()

    def remove_markers(self, lo: float, hi: float):
        """The markers between two moments of the recording taken away."""
        it = self.item
        if it is None:
            return
        marks = [float(m) for m in it.markers or [] if not lo - 1e-3 <= float(m) <= hi + 1e-3]
        if lib.write_meta(it.path, markers=marks):
            it.markers = marks
            self.tv.markers = marks
            self.tv.bump()

    # ---------------------------------------------------------------- playing
    def _time(self, t: float):
        seq = self.seq
        playing = self.view is not None and not self.view.paused
        if playing and seq.pieces and self._played is not None:     # past the pieces left out
            i = seq.index_at(t)
            if 0 <= i < len(seq.pieces) and not seq.pieces[i].on:
                j = next((k for k in range(i + 1, len(seq.pieces)) if seq.pieces[k].on), -1)
                if j < 0:
                    self.view.set_paused(True)
                else:
                    to = seq.span(j)[0]
                    if self._skip_to is None or abs(self._skip_to - to) > 0.01:
                        self._skip_to = to
                        self.view.seek(to)
            else:
                self._skip_to = None
        self.tv.set_pos(t)
        if playing:
            self.tv.follow(t)
        self.time.set_time(t, self.tv.fps)
        self._extras_tick(t)
        if not playing:
            self.mixer.show_at(t, False)

    def _duration(self, d: float):
        """The player knows the clip's length (better than its notes do): an untouched timeline takes it."""
        if self.item is None or self.item.kind == "screenshot" or self._played is not None or d <= 0:
            return
        self.seq.set_duration(d)
        data, self._pending_tl = self._pending_tl, None
        if data is not None and self.seq.load(data):
            self.tv.history.clear()
            self._sync_player()
        if self.tv.fitted:
            self.tv.fit()
        else:
            self.tv.bump()
        self._timeline_ui()

    def _paused(self, paused: bool):
        if paused:
            self._meters.stop()
            if self._shuttle > 0:
                self._shuttle_reset()
            if self.view is not None:
                self.mixer.show_at(self.view.time, False)
        else:
            if self._shuttle < 0:
                self._shuttle_reset()
            self._meters.start()
        theme.set_button_icon(self.play_btn, "play" if paused else "pause")
        self.play_btn.setToolTip(theme.tip(tr("Play") if paused else tr("Pause"), hotkeys.tip(self.s, "key_play")))

    def _toggle(self):
        if self.view is None or self.item is None:
            return
        if self._shuttle:                       # Space stops J and L, as in Premiere
            self._shuttle_key(0)
            return
        if self.view.paused and self.seq.pieces and self.tv.pos >= self.seq.length - 1.5 / max(1.0, self.tv.fps):
            self._seek(0.0)                     # at the end: from the start again
        self.view.toggle()

    def _shuttle_key(self, d: int):
        """J, K and L as in Premiere: L plays (again: faster, up to 8×), J plays backwards (again: faster), K stops."""
        if self.view is None or not self._moving():
            return
        s = self._shuttle
        if d == 0:
            self._shuttle_reset()
            self.view.set_paused(True)
            return
        if d > 0:
            self._back.stop()
            self._shuttle = 1 if s <= 0 else min(8, s * 2)
            self.view.set_speed(float(self._shuttle))
            self.view.set_paused(False)
        else:
            self._shuttle = -1 if s >= 0 else max(-8, s * 2)
            self.view.set_speed(1.0)
            self.view.set_paused(True)
            if s >= 0:
                self._back_at = self.tv.pos
            self._back.start()
        self._speed_ui()

    def _shuttle_back(self):
        """Backwards, a step every tick (the player can't play backwards)."""
        if self.view is None or self._shuttle >= 0:
            self._back.stop()
            return
        self._back_at -= abs(self._shuttle) * self._back.interval() / 1000.0
        if self._back_at <= 0:
            self._back_at = 0.0
            self._shuttle_reset()
        self._seek(self._back_at)

    def _shuttle_reset(self):
        self._back.stop()
        if self._shuttle:
            self._shuttle = 0
            if self.view is not None:
                self.view.set_speed(1.0)
        self._speed_ui()

    def _speed_ui(self):
        s = self._shuttle
        self.speed_badge.setText("" if s in (0, 1) else f"{s}×".replace("-", "\u2212"))
        self.speed_badge.setToolTip("" if s in (0, 1) else tr("Playing backwards") if s < 0 else tr("Playing faster"))
        self.speed_badge.setVisible(s not in (0, 1))

    def _seek(self, t: float):
        if self.view is None or self.item is None:
            return
        n = self.seq.length if self.seq.pieces else (self.view.duration or 0.0)
        t = max(0.0, min(t, n))
        self.tv.set_pos(t)
        self.time.set_time(t, self.tv.fps)
        self.view.seek(t)

    def _seek_to(self, t: float | None):
        if t is not None and self._moving():
            self._seek(t)

    def _step(self, n: int):
        if self.view:
            self._shuttle_reset()
            self.view.set_paused(True)
            self.view.step(n)

    def _frames(self, n: int):
        if self.view and self._moving():
            self._shuttle_reset()
            self.view.set_paused(True)
            self._seek(self.tv.pos + n / max(1.0, self.tv.fps))

    def _jump(self, dt: float):
        if self.view and self._moving():
            self._seek(self.tv.pos + dt)

    def _typed_time(self, t: float):
        self._seek_to(t)

    def set_in(self):
        if self._moving():
            self.tv.mark_in()

    def set_out(self):
        """Out with the frame at the playhead in it, as in Premiere."""
        if self._moving():
            self.tv.mark_out(min(self.seq.length, self.tv.pos + 1.0 / max(1.0, self.tv.fps)))

    def _go_in(self):
        self._seek_to(self.seq.inn)

    def _go_out(self):
        self._seek_to(max(self.seq.inn, self.seq.out_t - 1.0 / max(1.0, self.tv.fps)))

    # ---------------------------------------------------------------- saving
    def _load_choices(self):
        s = self.s
        self.target.setCurrentIndex(max(0, self.target.findData(s["export_target"])))
        self.custom_mb.blockSignals(True)
        self.custom_mb.setValue(int(s["export_mb"] or 20))
        self.custom_mb.blockSignals(False)
        self.gif_width.setCurrentIndex(max(0, self.gif_width.findData(int(s["gif_width"]))))
        self.gif_fps.setCurrentIndex(max(0, self.gif_fps.findData(int(s["gif_fps"]))))
        self.shape.setCurrentIndex(max(0, self.shape.findData(s["export_shape"])))
        self.fill.setCurrentIndex(max(0, self.fill.findData(s["export_fill"])))
        sp = s["export_split"]
        self.split_share.blockSignals(True)
        self.split_share.setValue(round(float(sp[2]) * 100) if isinstance(sp, list) and len(sp) == 3 else 40)
        self.split_share.blockSignals(False)
        self.speed.setCurrentIndex(max(0, self.speed.findData(float(s["export_speed"] or 1.0))))
        self.audio_fmt.setCurrentIndex(max(0, self.audio_fmt.findData(s["export_audio_format"])))

    def _frame_aspect(self) -> float:
        """The saved video's shape (width over height) when it's framed to one, 0 when it keeps the picture's."""
        if self.preset in ("copy", "audio"):
            return 0.0
        tgt = exporter.TARGET.get(self.target.currentData() or "", exporter.TARGETS[0])
        if self.preset == "share" and tgt.vertical:
            return edits.ASPECT["vertical"]
        return edits.ASPECT.get(self._shape_now(), 0.0)

    def _shape_now(self) -> str:
        return getattr(self, "_shape_over", None) or self.shape.currentData() or "keep"

    def _also_shapes(self) -> list[str]:
        """The other shapes ticked to be saved too (none where the shape can't be chosen)."""
        tgt = exporter.TARGET.get(self.target.currentData() or "", exporter.TARGETS[0])
        if self.preset in ("copy", "audio") or (self.preset == "share" and tgt.vertical):
            return []
        now = self.shape.currentData() or "keep"
        return [k for k, c in self.also_boxes.items() if c.isChecked() and k != now]

    def _also_jobs(self, folder: Path | None = None, stem: str = "") -> list:
        """The saves of the other shapes ticked: beside the clip, named for their shape (folder None), or beside the
        file chosen, named after it."""
        jobs, taken = [], []
        for k in self._also_shapes():
            self._shape_over = k
            try:
                j = self._job()
            finally:
                self._shape_over = None
            if isinstance(exporter.plan(j), str):
                continue
            ext = ".gif" if j.preset == "gif" else ".mp4"
            if folder is None:
                dest = exporter.out_path(j)
            else:
                dest = exporter._free(folder / f"{stem}{ext}", edits.SHAPE_TAG.get(k, "wide"), ext, taken)
            taken.append(dest)
            jobs.append(_replace(j, dest=str(dest)))
        return jobs

    def _choice(self, key: str, value):
        """A choice in how it's saved: kept for next time, and shown."""
        self.s.set(key, value)
        self._picture_state()
        self._preview_picture()
        self._update_hint()

    def _follow_say(self, text: str):
        """The line under Follow the action: what it's doing, or why it can't (none at all most of the time)."""
        self.follow_text.setText(text)
        self.follow_text.setVisible(bool(text))

    def _pick(self, key: str):
        self.preset = key
        self.s.set("export_preset", key)
        for k, c in self.options.items():
            c.set_on(k == key)
        self._picture_state()
        self._mix_changed()

    def _job(self) -> exporter.Job:
        """What Save would make now."""
        it = self.item
        parts = self.seq.parts() if it is not None and it.kind != "screenshot" else []
        a = min((x[0] for x in parts), default=0.0)
        b = max((x[1] for x in parts), default=float(it.duration or 0.0) if it else 0.0)
        return exporter.Job(
            it.path if it else "", a, b, self.preset, int(self.custom_mb.value()), self._sound_value(),
            list(self.tracks) if it else [], it.width if it else 0, it.height if it else 0,
            (it.fps if it and it.fps else (self.view.fps if self.view else 60.0)),
            target=self.target.currentData() or "discord", shape=self._shape_now(),
            fill=self.fill.currentData() or "crop", crop_pos=self.crop_pos.value() / 100,
            speed=float(self.speed.currentData() or 1.0), gif_width=int(self.gif_width.currentData() or 480),
            gif_fps=int(self.gif_fps.currentData() or 15), hdr=bool(it.hdr) if it else False,
            audio_format=self.audio_fmt.currentData() or "mp3", edit=self._edit())

    def _picture_state(self):
        """Which choices count for the way it's saved, and the preview cropped as an upright export will be."""
        share, copy, gif = self.preset == "share", self.preset == "copy", self.preset == "gif"
        audio = self.preset == "audio"
        tgt = exporter.TARGET.get(self.target.currentData() or "", exporter.TARGETS[0])
        self.target_row.setVisible(share)
        self.custom_mb_row.setVisible(share and tgt.limit_mb < 0)
        self.gif_row.setVisible(gif)
        self.audio_fmt_row.setVisible(audio)
        forced = share and tgt.vertical
        upright = not copy and not audio and (forced or (self.shape.currentData() or "keep") != "keep")
        fill = self.fill.currentData() or "crop"
        self.shape.setEnabled(not copy and not audio and not forced)
        self.also_row.setVisible(not copy and not audio and not forced)
        for k, c in self.also_boxes.items():
            c.setVisible(k != (self.shape.currentData() or "keep"))
        self.speed.setEnabled(not copy)
        self.fill.setEnabled(not copy and not audio)
        self.crop_pos.setEnabled(not copy and not audio)
        self.fill_row.setVisible(upright)
        split = upright and fill == "split" and self._frame_aspect() < 1
        self.part_row.setVisible(upright and (fill == "crop" or (fill == "split" and not split)))
        self.follow_row.setVisible(upright and fill == "crop")
        self.follow_box.setEnabled(not self.crop_box)
        self.follow_box.setToolTip(tr("The upright crop moves across to where things happen, gliding, not jumping")
                                   if not self.crop_box else tr("Follow the action works on the whole picture: take "
                                                                "the crop away to use it"))
        for w in self.split_rows:
            w.setVisible(split)
        if not split and self._overlay_mode == "split":
            self._overlay_mode = ""
            self._mode_ui()
        self.crop_pos.setEnabled(not copy and not audio and not (self.follow_box.isChecked() and not self.crop_box))
        for box, w in zip(self.picture_rows, (self.shape, self.fill, self.crop_pos, self.speed)):
            for lab in box.findChildren(QLabel):
                lab.setEnabled(w.isEnabled())
        note = (tr("Same quality keeps the picture as it was recorded: choose another way to save to change its shape, "
                "speed, zoom, colour or text.") if copy else tr("Sound only keeps no picture; the speed still counts.") if audio
                else (tr("{name} take upright videos.", name=tgt.name) if " and " in tgt.name
                      else tr("{name} takes upright videos.", name=tgt.name)) if forced
                else "")
        if upright and fill == "split" and not split:
            note = (note + " " if note else "") + tr("Two parts one above the other need a shape taller than it's "
                                                     "wide: it's cropped instead.")
        self.picture_note.setText(note)
        self.picture_note.setVisible(bool(note))
        self.sound.setEnabled(not gif and self.item is not None and self.item.kind != "screenshot")
        i = self.sound.findData("all")
        if i >= 0 and self.sound.count() > 2:
            self.sound.setItemText(i, tr("Every track, each in a file") if audio else tr("Every track"))
        self._extras_state()
        self._crop_preview()

    def _crop_preview(self, moving: bool = False):
        """The player shows the part of the picture the save keeps: the free crop, the zoom inside it, then an upright
        crop inside that (where they are now, when they move). Framed with blurred or black sides or two parts, the
        player's filters make the frame (_preview_picture) and nothing more is cropped here. While the parts hidden
        or the crop are placed, all of the picture; while the two parts are, all of the part the crop keeps.
        `moving`: only the playhead moved, so the choices are those worked out last time."""
        if self.view is None:
            return
        it = self.item
        ov = getattr(self, "pic_overlay", None)
        if not it or it.kind in ("screenshot", "audio") or not it.width:
            self.view.set_crop("")
            return
        W, H = it.width, it.height
        cr = edits.crop_px(self.crop_box, W, H) if self.crop_box else None
        mode = ov.mode if ov is not None else ""
        if mode in ("hide", "crop"):
            self.view.set_crop("")
            ov.aspect = W / max(1, H)
            ov.update()
            return
        if mode == "split":
            self.view.set_crop(f"{cr[2]}x{cr[3]}+{cr[0]}+{cr[1]}" if cr else "")
            ov.aspect = (cr[2] / max(1, cr[3])) if cr else W / max(1, H)
            ov.update()
            return
        basis = getattr(self, "_crop_basis", None)
        if not moving or basis is None:
            job = self._job()
            basis = self._crop_basis = (job.preset not in ("copy", "audio"), job.edit, job.kept_seconds,
                                        job.vertical and job.fill not in ("blur", "bars") and not job.split,
                                        bool(job.edit.follow) and not cr, job.aspect,
                                        job.vertical and (job.fill in ("blur", "bars") or job.split))
        picture, edit, kept, upright, following, aspect, framed = basis
        if picture and framed:                          # the player's filters make the whole frame
            self.view.set_crop("")
            if ov is not None:
                ov.aspect = aspect
                ov.update()
            return
        x0, y0, w0, h0 = 0.0, 0.0, float(W), float(H)
        if picture and cr:
            x0, y0, w0, h0 = (float(v) for v in cr)
        if picture:
            zoom = edit.zoom
            if zoom and edit.zoom_move:
                out_t = self.seq.to_out(float(self.view.time or 0.0)) if self.seq.pieces else float(self.view.time or 0.0)
                zoom = edits.zoom_now(edit, float(out_t or 0.0), kept)
            zr = edits.zoom_rect(zoom, int(w0), int(h0))
            if zr:
                x0, y0, w0, h0 = x0 + zr[0], y0 + zr[1], float(zr[2]), float(zr[3])
        if upright and picture:
            a = aspect or 9 / 16
            cw = min(w0, int(h0 * a) // 2 * 2)
            ch = min(h0, int(w0 / a) // 2 * 2)
            # following: where the crop is at this moment of the recording (its path is in the recording's time)
            where = follow_where(self.follow_rec, float(self.view.time or 0.0)) if following and self.follow_rec else \
                self.crop_pos.value() / 100
            if following and self.follow_rec:           # the path is across the whole picture: as the save has it
                x = (W - cw * W / w0) * where * w0 / W if w0 else 0.0
            else:
                x = (w0 - cw) * where
            y = (h0 - ch) * (self.crop_pos.value() / 100)
            x0, y0, w0, h0 = x0 + x, y0 + y, cw, ch
        if (int(x0), int(y0), int(w0), int(h0)) == (0, 0, W, H):
            self.view.set_crop("")
        else:
            self.view.set_crop(f"{int(w0)}x{int(h0)}+{int(x0)}+{int(y0)}")
        if ov is not None:
            ov.aspect = w0 / max(1.0, h0)
            ov.update()

    # ---------------------------------------------------------------- the upright crop following the action
    def _follow_toggled(self, on: bool):
        it = self.item
        self._picture_state()
        if on and it is not None and self._follow_for != it.path:
            self._follow_find(it)
        else:
            self._follow_shown()
            self._edit_changed()
            self._crop_preview()
        self._resets_ui()

    def _follow_find(self, it):
        from . import follow
        path, dur, W, H = it.path, float(it.duration or 0.0), it.width, it.height
        self._follow_for, self.follow_rec = path, []
        self._follow_say(tr("Finding the action…"))

        def work():
            pts = follow.crop_path(follow.centres(path, 0.0, dur, cancel=lambda: self._follow_for != path), W, H)

            def done():
                if self._follow_for != path:
                    return
                self.follow_rec = pts
                if not pts:
                    self._follow_say(tr("The action couldn't be found in this clip."))
                    self._follow_for = ""
                    return
                self._follow_shown()
                self._edit_changed()
                self._crop_preview()
            self._ready.emit(done)
        threading.Thread(target=work, daemon=True, name="follow").start()

    def _follow_shown(self):
        self._follow_say("")                    # the preview moving with it says the rest

    def _follow_part(self) -> list:
        """The crop's path for the part saved, in its time (none unless following)."""
        if not self.follow_box.isChecked() or not self.follow_rec:
            return []
        from . import follow
        return follow.in_part(self.follow_rec, self.seq.parts())

    def _update_hint(self):
        """Under the ways to save: what it will be, and anything to know first."""
        self.hint.setProperty("role", "dim")
        lines: list[str] = []
        role = "dim"
        it = self.item
        if it and self.preset == "audio":
            job = self._job()
            outs = exporter.sound_paths(job)
            if not outs:
                lines.append(tr("Choose the sound to keep: Sound only can't be saved without it."))
                role = "warn"
            else:
                lines.append(exporter.AUDIO_NOTES.get(job.audio_format, ""))
                if len(outs) > 1:
                    lines.append(tr("{count} files, one for each track.", count=len(outs)))
                if job.speed != 1:
                    lines.append(tr("{out_seconds:.1f} s long at {speed:g}×.", out_seconds=job.out_seconds, speed=job.speed))
        elif it and self.seq.out_length() > 0.05 and self.preset != "copy":
            job = self._job()
            plan = exporter.plan(job)
            if self.preset == "share":
                lines.append(job.tgt.note)
            if isinstance(plan, str):
                lines.append(plan)
                role = "warn"
            elif self.preset == "gif":
                secs = job.out_seconds
                lines.append(tr("{width} × {height}, {fps:g} frames a second, no sound.", width=plan.width, height=plan.height, fps=plan.fps))
                if secs > 15:
                    lines.append(tr("GIFs get big fast: this one is {secs:.0f} s long. Under 10 s is best.", secs=secs))
                    role = "warn"
            else:
                rate = tr(", {value:.1f} Mbit/s", value=plan.video_kbps / 1000) if plan.video_kbps else ""
                lines.append(tr("{width} × {height} at {fps:g} frames a second{rate}.", width=plan.width, height=plan.height, fps=plan.fps, rate=rate)
                             + (f" ({plan.note[0].upper() + plan.note[1:]}.)" if plan.note else ""))
                t = job.tgt
                if self.preset == "share" and t.longest and job.out_seconds > t.longest:
                    lines.append(tr("Longer than {value}:{value2:02d}: {name} takes that only with Premium.", value=t.longest // 60, value2=t.longest % 60, name=t.name))
                    role = "warn"
            if job.speed != 1 and not isinstance(plan, str):
                lines.append(tr("{out_seconds:.1f} s long at {speed:g}×.", out_seconds=job.out_seconds, speed=job.speed) + (
                    tr(" Slow motion is smoothest from clips recorded at a high frame rate.") if job.speed < 1 and
                    (job.fps or 60) * job.speed < 30 else ""))
            if job.hdr:
                lines.append(tr("This clip is in HDR: it's saved in SDR, so it looks right everywhere."))
        if it and it.kind != "screenshot":
            more, more_role = self._extras_hint(self._job())
            lines += more
            if more_role == "warn":
                role = "warn"
        why = self._replace_why()
        lines.append(why)                       # why Save can't take the clip's place, when it can't
        text = "\n".join(x for x in lines if x)
        self.hint.setText(text)
        self.hint.setProperty("role", role)
        self.hint.setVisible(bool(text))
        self.hint.style().unpolish(self.hint)
        self.hint.style().polish(self.hint)
        self._save_ui(why)
        self._resets_ui()

    def _can_save(self) -> bool:
        it = self.item
        return it is not None and it.kind != "screenshot" and not self.exporter.busy and self._replacing is None

    def _replace_why(self) -> str:
        """Why Save can't put what's in the editor in the clip's place ("" when it can)."""
        it, p = self.item, self.preset
        if it is None or it.kind == "screenshot":
            return ""
        if p == "gif":
            return tr("A GIF can't take the clip's place: Save as makes it a file of its own.")
        if it.kind == "audio" and p != "audio":
            return tr("A sound clip is saved over only as sound: choose Sound only, or use Save as.")
        if it.kind != "audio" and p == "audio":
            return tr("Sound only can't take the video's place: Save as makes it a file of its own.")
        if p == "audio" and len(exporter.sound_paths(self._job())) > 1:
            return tr("A file for each track can't take the clip's place: choose one sound, or use Save as.")
        return ""

    def _save_ui(self, why: str | None = None):
        if not getattr(self, "_built", False):
            return
        moving = self.item is not None and self.item.kind != "screenshot"
        self._save_why = self._replace_why() if why is None else why
        idle = not self.exporter.busy and self._replacing is None
        self.save_btn.setEnabled(moving and idle and not self._save_why)
        self.save_as_btn.setEnabled(moving and idle)

    def _ready_job(self) -> exporter.Job | None:
        """What Save would make, or None when something has to be chosen first (said in the panel)."""
        job = self._job()
        if (self.sound.currentData() == "heard" and not self.mixer.heard()) or (
                job.preset == "audio" and not exporter.sound_paths(job)):
            self.sound.setFocus()
            self._mix_changed()
            return None
        plan = exporter.plan(job) if job.preset not in ("copy", "audio") else None
        if isinstance(plan, str):
            self._update_hint()
            return None
        return job

    def save(self):
        """Save over the clip: it becomes what's in the editor. The new file is made beside it first; only once it's
        whole does it take the clip's place, and the old clip goes to the Recycle Bin."""
        if not self._can_save():
            return
        why = self._replace_why()
        if why:
            self.notify(why, "warn")
            return
        job = self._ready_job()
        if job is None:
            return
        src = Path(job.source)
        ext = "." + job.audio_format if job.preset == "audio" else ".mp4"
        final = src.with_suffix(ext)
        if os.path.normcase(str(final)) != os.path.normcase(str(src)) and final.exists():
            final = exporter._free(src, "edit", ext)        # another file has the name it would take
        made = src.with_name(f"~{src.stem} (saving){ext}")  # "~": not taken for a clip while it's made
        self._replacing = (str(src), str(final), job)
        self._start_all(_replace(job, dest=str(made)), self._also_jobs())

    def save_as(self):
        """Save as a new file, named and put where you choose; the clip stays as it is."""
        if not self._can_save():
            return
        job = self._ready_job()
        if job is None:
            return
        if job.preset == "audio":
            outs = exporter.sound_paths(job)
            ext = outs[0][0].suffix
            name = outs[0][0].name if len(outs) == 1 else Path(job.source).stem + ext
        else:
            first = exporter.out_path(job)
            ext, name = first.suffix, first.name
        folder = self.s["editor_save_dir"]
        if not folder or not os.path.isdir(folder):
            folder = str(Path(job.source).parent)
        kinds = {".mp4": tr("Video"), ".gif": "GIF"}
        filt = f"{kinds.get(ext, ext[1:].upper())} (*{ext})"
        path, _ = QFileDialog.getSaveFileName(self.window(), tr("Save as a new file"), str(Path(folder) / name), filt)
        if not path:
            return
        path = os.path.normpath(path)
        if not path.lower().endswith(ext):
            path += ext
        self.s.set("editor_save_dir", str(Path(path).parent))
        if os.path.normcase(path) == os.path.normcase(os.path.normpath(job.source)):
            self.save()                         # the clip itself chosen: saved over it, the safe way
            return
        self._start_all(_replace(job, dest=path), self._also_jobs(Path(path).parent, Path(path).stem))

    def _start_all(self, job: exporter.Job, also: list):
        """The save, the other shapes ticked first (each a file of its own); one going wrong stops the rest."""
        self._also_todo = list(also)
        self._also_main = job
        self._also_made: list[str] = []
        self._also_count = len(also) + 1
        self._start(self._also_todo.pop(0) if self._also_todo else job)

    def _start(self, job: exporter.Job):
        self._saving = job
        self.status.show()
        self.bar.show()
        self.bar.setValue(0)
        self.status_text.setProperty("role", "dim")
        self.status_text.style().unpolish(self.status_text)
        self.status_text.style().polish(self.status_text)
        self.status_text.setText(tr("Saving…"))
        for w in self.res_row:
            w.hide()
        self.save_btn.hide()
        self.save_as_btn.hide()
        self.cancel_btn.show()
        self.exporter.start(job)

    def _progress(self, f: float):
        n = getattr(self, "_also_count", 1)
        if n > 1:
            k = len(self._also_made) + 1
            self.bar.setValue(int((k - 1 + f) / n * 1000))
            self.status_text.setText(tr("Saving {n} of {count}… {number} %", n=k, count=n, number=int(f * 100)))
            return
        self.bar.setValue(int(f * 1000))
        self.status_text.setText(tr("Saving… {number} %", number=int(f * 100)))

    def _also_done(self, ok: bool, path: str, msg: str) -> bool:
        """A shape saved too has finished: the next one (or the save itself) started. False: it wasn't one."""
        job = getattr(self, "_saving", None)
        main = getattr(self, "_also_main", None)
        if job is None or main is None or job is main:
            return False
        if not ok:                                  # (cancelled too): the rest aren't made
            self._also_todo, self._also_main, self._also_count = [], None, 1
            self._replacing = None
            self.cancel_btn.hide()
            self.save_btn.show()
            self.save_as_btn.show()
            self.bar.hide()
            self._save_ui()
            made = len(self._also_made)
            self._said(msg + (" " + trn("{n} other shape was saved before it.",
                                        "{n} other shapes were saved before it.", made) if made else ""), "bad")
            return True
        for p in [p for p in (self.exporter.saved or [path]) if os.path.exists(p)] or [path]:
            self._also_made.append(p)
            padlog.write(p, self._inputs_after(padlog.read(job.source), job, self.exporter.made_parts, p))
            self.library.add(p)
        self._start(self._also_todo.pop(0) if self._also_todo else main)
        return True

    def _also_note(self) -> str:
        """After the save itself, the other shapes' files named (" Also saved: …"), and the series over."""
        made = list(getattr(self, "_also_made", []) or [])
        self._also_made, self._also_main, self._also_count = [], None, 1
        if not made:
            return ""
        return " " + tr("Also saved: {names}.", names=", ".join(Path(p).name for p in made))

    def _said(self, text: str, role: str):
        self.status_text.setText(text)
        self.status_text.setProperty("role", role)
        self.status_text.style().unpolish(self.status_text)
        self.status_text.style().polish(self.status_text)

    def _exported(self, ok: bool, path: str, msg: str):
        if self._also_done(ok, path, msg):
            return
        self.cancel_btn.hide()
        self.save_btn.show()
        self.save_as_btn.show()
        self.bar.hide()
        repl = self._replacing
        if ok and repl is not None:
            self._swap_in(repl, path)
            return
        self._replacing = None
        self._save_ui()
        if ok:
            saved = [p for p in (self.exporter.saved or [path]) if os.path.exists(p)] or [path]
            self._last_saved = path
            size = sum(os.path.getsize(p) for p in saved if os.path.exists(p))
            also = self._also_note()
            if len(saved) > 1:
                self._said(tr("Saved {count} files, one for each track ({size_text})", count=len(saved), size_text=size_text(size)) + also, "good")
            else:
                self._said(tr("Saved as {name} ({size_text})", name=Path(path).name, size_text=size_text(size)) + also, "good")
            for w in self.res_row:
                w.show()
            job = getattr(self, "_saving", None)
            if job is not None and len(saved) == 1:     # Save as: the controller's changes go with the copy
                padlog.write(saved[0], self._inputs_after(padlog.read(job.source), job, self.exporter.made_parts,
                                                          saved[0]))
            for p in saved:
                self.library.add(p)
        else:
            also = self._also_note()
            self._said(msg + (" " + tr("The other shapes were saved.") if also else ""), "bad")

    # ---------------------------------------------------------------- saving over the clip
    def _swap_in(self, repl: tuple, made: str):
        """Save over the clip, its second half: the player lets go of the clip, then the new file takes its place."""
        old, final, job = repl
        here = self.item is not None and os.path.normcase(self.item.path) == os.path.normcase(old)
        if here:
            self._flush_timeline()
            if self.view is not None:
                self.view.unload()
        self._said(tr("Putting it in the clip's place…"), "dim")
        self._swap = {"old": old, "final": final, "made": made, "job": job, "here": here, "tries": 0,
                      "recycled": False, "meta": lib.read_meta(old), "parts": self.exporter.made_parts,
                      "inputs": padlog.read(old)}
        QTimer.singleShot(150, self._swap_try)

    def _swap_try(self):
        st = self._swap
        old, final, made = st["old"], st["final"], st["made"]
        try:
            if os.path.exists(old):
                got = QFile.moveToTrash(old)
                st["recycled"] = bool(got[0] if isinstance(got, tuple) else got)
                if not st["recycled"] and os.path.normcase(final) != os.path.normcase(old):
                    os.remove(old)              # no Recycle Bin on that drive: changed for good, as Save says
            os.replace(made, final)             # (over the clip itself when it couldn't be recycled)
        except OSError:
            st["tries"] += 1
            if st["tries"] < 12:                # something else still has it open: a few seconds' patience
                QTimer.singleShot(250, self._swap_try)
            else:
                self._swap_failed()
            return
        self._replacing = None
        self._save_tl.stop()                    # the timeline's edits are in the file now: not kept for it again
        if os.path.normcase(final) != os.path.normcase(old):
            lib.move_notes(old, final)
            if os.path.normcase(old) in self.library.stars:
                self.library.stars.discard(os.path.normcase(old))
                self.library.set_star(final, True)
            self.library.moved(old, final)
        lib.write_meta(final, **self._notes_after(st["meta"], st["job"], st["parts"], final))
        padlog.write(final, self._inputs_after(st["inputs"], st["job"], st["parts"], final))
        self.library.remove(old)
        self.library.add(final)
        size = os.path.getsize(final) if os.path.exists(final) else 0
        text = tr("Saved over the clip ({size_text}).", size_text=size_text(size))
        if st["recycled"]:
            text += " " + tr("The old one is in the Recycle Bin.")
        text += self._also_note()
        self._last_saved = final
        if st["here"] and (self.item is None or os.path.normcase(self.item.path) == os.path.normcase(old)):
            self.load(final)                    # the clip as it is now, to go on from
            self.status.show()
            self._said(text, "good")
            for w in self.res_row:
                w.setVisible(w is not self.res_open)
        else:
            self.notify(text, "good")
        self._save_ui()

    def _swap_failed(self):
        """The clip stayed open in another program: what was made is kept as a file of its own instead."""
        st = self._swap
        self._replacing = None
        old, made = st["old"], st["made"]
        keep = exporter._free(Path(old), "edit", Path(made).suffix)
        try:
            os.replace(made, keep)
            self.library.add(str(keep))
            self._last_saved = str(keep)
            text = tr("The clip couldn't be replaced: is it open in another program? What you made is saved as "
                      "{name}.", name=keep.name)
        except OSError:
            text = tr("The clip couldn't be replaced: is it open in another program?")
        text += self._also_note()
        if st["here"] and os.path.exists(old) and self.item is not None and \
                os.path.normcase(self.item.path) == os.path.normcase(old):
            self._reload_player(min(self.tv.pos, self.seq.length), True)
        self.status.show()
        self._said(text, "bad")
        self._save_ui()

    @staticmethod
    def _saved_parts(job: exporter.Job, made: list | None, path: str) -> tuple[list, float]:
        """The parts of the clip in the file saved, and its speed. made: where the parts really started (Same quality
        starts on a key picture; None: one part, from the key picture before it, found by its length)."""
        parts = list(made or job.parts)
        if made is None and job.preset == "copy" and len(parts) == 1:
            a, b = parts[0]
            got = float(lib.probe(path).get("duration") or 0.0)
            parts = [(max(0.0, a - max(0.0, got - (b - a))), b)] if got else parts
        return parts, (job.speed if job.preset != "copy" else 1.0)

    def _inputs_after(self, data: dict | None, job: exporter.Job, made: list | None, path: str) -> dict | None:
        """The controller's changes in the file saved: none if it's sound only, or if they're drawn on it now."""
        if not data or job.preset == "audio" or (job.edit.inputs is not None and job.preset != "copy"):
            return None
        parts, speed = self._saved_parts(job, made, path)
        return padlog.cut(data, parts, speed)

    def _notes_after(self, meta: dict, job: exporter.Job, made: list | None, path: str) -> dict:
        """The clip's notes for what it is now. Its pieces, In and Out are in the file itself, so the timeline starts
        afresh; markers, the card's moment and captions move to where their moments are now (and go if those were
        cut); the tracks' names stay only if every track was kept as it was."""
        parts, speed = self._saved_parts(job, made, path)

        def moved(t):
            at = 0.0
            for a, b in parts:
                if a - 1e-6 <= t <= b + 1e-6:
                    return round((at + t - a) / max(0.05, speed), 3)
                at += b - a
            return None
        out: dict = {"timeline": None}
        marks = [m for m in (moved(float(t)) for t in meta.get("markers") or [] if isinstance(t, (int, float)))
                 if m is not None]
        out["markers"] = marks or None
        c = meta.get("cover")
        out["cover"] = moved(float(c)) if isinstance(c, (int, float)) else None
        caps = meta.get("captions")
        if isinstance(caps, dict) and caps.get("lines"):
            burned = job.edit.captions_burn and job.preset != "copy"
            lines = []
            for line in caps["lines"] if not burned else []:
                if len(line) != 3:
                    continue
                a, b = moved(float(line[0])), moved(float(line[1]))
                if a is not None:
                    lines.append([a, b if b is not None else round(a + (float(line[1]) - float(line[0])) / speed, 3),
                                  line[2]])
            out["captions"] = {**caps, "lines": lines} if lines else None
        if not (job.preset in ("copy", "high") and job.sound == "all" and job.edit.music is None):
            out["tracks"], out["programs"] = None, None
        return out

    # ---------------------------------------------------------------- the file
    def _star(self, on: bool):
        if self.item:
            self.library.set_star(self.item.path, on)
            theme.set_button_icon(self.star_btn, "star_fill" if on else "star", "accent" if on else "auto")

    def _copy(self):
        if self.item:
            copy_file([self.item.path])
            self.notify(tr("Copied. Paste it in a chat or a folder."), "good")

    def _rename(self):
        if not self.item:
            return
        path = self.item.path
        d = RenameDialog(self.window(), path)
        if d.exec() and d.new_path:
            self._flush_timeline()
            was = self.tv.pos
            if self.view:
                self.view.unload()
            if rename_file(self.library, path, d.new_path):
                self.library.scan()
                QTimer.singleShot(250, lambda: self._reload(d.new_path, was))
            else:
                self.notify(tr("It couldn't be renamed. Is it open in another program?"), "bad")
                self._reload_player(was, True)

    def _reload(self, path: str, at: float):
        self.load(path)
        if self.view and self._moving():
            self._reload_player(min(at, self.seq.length), True)

    def shutdown(self):
        self._flush_timeline()
        self.exporter.cancel()
        self.speech.cancel()
        if self.view:
            self.view.shutdown()


def rename_file(library, old: str, new: str) -> bool:
    try:
        os.replace(old, new)
    except OSError:
        return False
    lib.move_notes(old, new)
    if os.path.normcase(old) in library.stars:
        library.stars.discard(os.path.normcase(old))
        library.set_star(new, True)
    library.moved(old, new)
    library.remove(old)
    return True


# ---------------------------------------------------------------- the page

class ClipsPage(QWidget):
    goCapture = Signal()
    goOpen = Signal(str)                    # Open in its menu: the window shows the Clips page with it
    pendingChanged = Signal()               # deleted (waiting for the Recycle Bin) or undone: other lists follow
    _later = Signal(object)                 # work done on a worker thread, finished here

    def __init__(self, settings, library, notify):
        super().__init__()
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.s, self.library, self.notify = settings, library, notify
        self.pending: dict[str, float] = {}       # deleted, waiting for Undo: path -> when
        self._flush_timer = QTimer(self, singleShot=True, interval=6000, timeout=self.flush_deletes)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack)

        # ---- the grid, with what to show (everything, a game, a collection) on its left
        self.scope: tuple = ("all",)
        self._shelf_was = None
        grid_page = QWidget()
        grid_page.setObjectName("page")
        outer = QHBoxLayout(grid_page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.shelf = Shelf()
        self.shelf.picked.connect(self.show_scope)
        self.shelf.dropped.connect(self._dropped)
        self.shelf.newWanted.connect(self._new_collection)
        self.shelf.menuWanted.connect(self._collection_menu)
        self.shelf_panel = ShelfPanel(self.shelf)
        outer.addWidget(self.shelf_panel)
        body = QWidget()
        outer.addWidget(body, 1)
        gl = QVBoxLayout(body)
        gl.setContentsMargins(28, 40, 20, 0)
        gl.setSpacing(14)
        head = QHBoxLayout()
        head.setSpacing(10)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.title = theme.label(tr("Clips"), "Title")
        titles.addWidget(self.title)
        self.count = theme.label("", "Body", "dim")
        titles.addWidget(self.count)
        head.addLayout(titles, 1)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search by name"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(theme.icon("search", "dim"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setFixedWidth(240)
        self.search.textChanged.connect(lambda _: self.refresh())
        head.addWidget(self.search, 0, Qt.AlignmentFlag.AlignBottom)
        gl.addLayout(head)
        bar = QHBoxLayout()
        self.filter = Segmented([f[0] for f in FILTERS])
        self.filter.changed.connect(lambda _: self.refresh())
        bar.addWidget(self.filter)
        self.starred = QToolButton()
        self.starred.setCheckable(True)
        self.starred.setText(tr("Starred"))
        self.starred.setIcon(theme.icon("star"))
        self.starred.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.starred.setProperty("kind", "text")
        self.starred.setMinimumHeight(theme.H_CONTROL)
        self.starred.toggled.connect(lambda on: (theme.set_button_icon(self.starred, "star_fill" if on else "star",
                                                                       "accent" if on else "auto"), self.refresh()))
        bar.addWidget(self.starred)
        bar.addStretch(1)
        gl.addLayout(bar)
        self.grid_stack = QStackedWidget()
        self.grid = CardGrid()
        self.grid.opened.connect(self.open)
        self.grid.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self._menu)
        self.grid.itemSelectionChanged.connect(self._selection)
        self.grid_stack.addWidget(self.grid)
        self.empty = EmptyState("clips", tr("Nothing saved yet"), "", tr("Go to Capture"))
        self.empty.button.clicked.connect(self.goCapture.emit)
        self.grid_stack.addWidget(self.empty)
        self.no_match = EmptyState("search", tr("Nothing matches"), tr("Try other words, or show everything."), tr("Show everything"))
        self.no_match.button.clicked.connect(self._show_all)
        self.grid_stack.addWidget(self.no_match)
        self.coll_empty = EmptyState("layers", tr("Nothing in this collection yet"),
                                     tr("Drag clips onto its name on the left, or right-click clips and choose "
                                     "Add to collection."), tr("Show everything"))
        self.coll_empty.button.clicked.connect(self._show_all)
        self.grid_stack.addWidget(self.coll_empty)
        gl.addWidget(self.grid_stack, 1)
        self.stack.addWidget(grid_page)
        self.grid_page = grid_page

        # ---- the editor
        self.editor = Editor(settings, library, notify)
        self.editor.back.connect(self.show_grid)
        self.joiner = exporter.Joiner(settings)
        self.joiner.progress.connect(self._join_progress)
        self.joiner.finished.connect(self._joined)
        self._joining = 0
        # saving several at once, one after another, the whole of each
        self.batch = exporter.Exporter(settings)
        self.batch.progress.connect(self._batch_progress)
        self.batch.finished.connect(self._batch_one)
        self._batch: list = []
        self._batch_n = 0
        self._batch_saved: list[str] = []
        self._batch_failed = 0
        self._for_discord = False               # the save under way is Copy for Discord: copied when it's done
        self._retagging = False
        self._later.connect(lambda fn: fn(), Qt.ConnectionType.QueuedConnection)
        self.editor.deleteRequested.connect(lambda p: self.delete([p]))
        self.stack.addWidget(self.editor)

        self.keys = Bindings(settings, grid_page, {
            "key_clips_delete": lambda: self.delete(self.grid.paths()), "key_clips_rename": self._rename_selected,
            "key_clips_copy": lambda: self._copy(self.grid.paths()), "key_clips_search": self.search.setFocus})
        library.changed.connect(self.refresh)
        settings.changed.connect(lambda k: k in ("hotkey_save", "replay_seconds") and self._empty_text())
        self._empty_text()
        QApplication.instance().aboutToQuit.connect(self.flush_deletes)
        self.refresh()

    def _empty_text(self):
        secs = int(self.s["replay_seconds"])
        length = trn("{n} minute", "{n} minutes", secs // 60) if secs >= 60 and secs % 60 == 0 else \
            trn("{n} second", "{n} seconds", secs)
        self.empty.findChildren(QLabel)[-1].setText(
            tr("Press {s} while you play to save the last {length} as a clip. Recordings, screenshots and microphone takes show up here too.", s=self.s['hotkey_save'], length=length))

    # ---------------------------------------------------------------- the list
    def refresh(self):
        kinds = FILTERS[self.filter.current][1]
        words = self.search.text().strip().lower().split()
        every = [i for i in self.library.all() if i.path not in self.pending]
        self._fill_shelf(every)
        items = self._in_scope(every)
        total = len(items)
        shown = [i for i in items if (kinds is None or i.kind in kinds) and (not self.starred.isChecked() or i.starred)
                 and all(w in i.title.lower() for w in words)]
        chosen = set(self.grid.paths())
        current = self.grid.currentItem().data(Qt.ItemDataRole.UserRole).path if self.grid.currentItem() else None
        self.grid.setUpdatesEnabled(False)
        self.grid.clear()
        for it in shown:
            w = QListWidgetItem()
            w.setData(Qt.ItemDataRole.UserRole, it)
            w.setData(Qt.ItemDataRole.AccessibleTextRole, f"{it.title}, {kind_name(it)}, {it.length_text()}")
            w.setToolTip(it.title)
            self.grid.addItem(w)
            if it.path in chosen:
                w.setSelected(True)
            if it.path == current:
                self.grid.setCurrentItem(w)
        self.grid.setUpdatesEnabled(True)
        size = sum(i.size for i in items)
        self.count.setText(trn("{n} item  ·  {size}", "{n} items  ·  {size}", total, size=size_text(size)) if total else "")
        if shown:
            page = self.grid
        elif total:
            page = self.no_match
        elif self.scope[0] == "coll":
            page = self.coll_empty
        else:
            page = self.empty if not every else self.no_match
        self.grid_stack.setCurrentWidget(page)

    # ---------------------------------------------------------------- games and collections
    def _games(self, items: list) -> list[tuple[str, str, int]]:
        """(key, name, how many) for each game with clips, the most first."""
        seen: dict[str, list] = {}
        for i in items:
            if i.game_key:
                seen.setdefault(i.game_key, []).append(i)
        out = []
        for key, its in seen.items():
            newest = max(its, key=lambda i: i.created)
            out.append((key, newest.game or key, len(its)))
        out.sort(key=lambda g: (-g[2], g[1].lower()))
        return out

    def _fill_shelf(self, every: list):
        keys = {os.path.normcase(os.path.normpath(i.path)) for i in every}
        colls = [(n, len(self.library.collection(n) & keys)) for n in self.library.collections()]
        state = (len(every), tuple(self._games(every)), tuple(colls))
        if state != self._shelf_was:
            self._shelf_was = state
            self.shelf.fill(state[0], list(state[1]), colls)
        if self.shelf.current != self.scope:          # what was shown isn't there any more (its game, its collection)
            self.scope = self.shelf.current
        self.title.setText(self._scope_name(self.scope))

    def _scope_name(self, scope) -> str:
        if scope[0] == "game":
            return next((name for key, name, _n in self._games(self.library.all()) if key == scope[1]), tr("Clips"))
        if scope[0] == "coll":
            return scope[1]
        return tr("Clips")

    def _in_scope(self, items: list) -> list:
        if self.scope[0] == "game":
            return [i for i in items if i.game_key == self.scope[1]]
        if self.scope[0] == "coll":
            keys = self.library.collection(self.scope[1])
            return [i for i in items if os.path.normcase(os.path.normpath(i.path)) in keys]
        return items

    def show_scope(self, scope):
        """Show everything, one game's clips, or a collection."""
        if scope == self.scope:
            return
        self.scope = scope
        self.shelf.current = scope
        self.shelf.show_scope(scope)
        self.grid.clearSelection()
        self.refresh()
        self.grid.scrollToTop()

    def _known(self, files: list[str]) -> list[str]:
        """Those of the files that are in the list (not some other file dropped from a folder)."""
        have = {os.path.normcase(os.path.normpath(p)): p for p in self.library.items if p not in self.pending}
        return [have[k] for k in dict.fromkeys(os.path.normcase(os.path.normpath(f)) for f in files) if k in have]

    def _dropped(self, name: str, files: list[str]):
        known = self._known(files)
        if known:
            self._add_to(name, known)
        elif files:
            self.notify(tr("Only clips from this list can go in a collection."), "info")

    def _add_to(self, name: str, paths: list[str]):
        if not paths:
            return
        before = self.library.collection(name)
        added = [p for p in paths if os.path.normcase(os.path.normpath(p)) not in before]
        if not added:
            self.notify(trn("It's in {name} already.", "They're in {name} already.", len(paths), name=name), "info")
            return
        self.library.add_to(name, added)
        self.notify(trn("1 clip put in {name}.", "{n} clips put in {name}.", len(added), name=name), "good", tr("Undo"), lambda: self.library.remove_from(name, added))

    def _take_out(self, name: str, paths: list[str]):
        keys = self.library.collection(name)
        out = [p for p in paths if os.path.normcase(os.path.normpath(p)) in keys]
        if not out:
            return
        self.library.remove_from(name, out)
        self.notify(trn("1 clip taken out of {name}.", "{n} clips taken out of {name}.", len(out), name=name), "info", tr("Undo"), lambda: self.library.add_to(name, out))

    def _taken(self, name: str, but: str = "") -> bool:
        return any(n.lower() == name.lower() and n != but for n in self.library.collections())

    def _new_collection(self, paths: list[str] | None = None):
        paths = self._known(paths or [])
        d = NameDialog(self.window(), tr("New collection"), tr("Create"), taken=self._taken)
        if not d.exec() or not d.name:
            return
        name = self.library.new_collection(d.name, paths)
        if paths:
            self.notify(trn("Made {name}, with 1 clip in it.", "Made {name}, with {n} clips in it.", len(paths), name=name), "good", tr("Show"), lambda: self.show_scope(("coll", name)))
        else:
            self.show_scope(("coll", name))

    def _collection_menu(self, name: str, at):
        m = QMenu(self)
        a_show = m.addAction(theme.icon("layers"), tr("Show"))
        a_rename = m.addAction(theme.icon("rename"), tr("Rename…"))
        m.addSeparator()
        a_del = m.addAction(theme.icon("delete"), tr("Delete the collection"))
        a_del.setToolTip(tr("The clips in it stay where they are."))
        m.aboutToShow.connect(lambda: theme.round_popup(m))
        got = m.exec(at)
        if got is a_show:
            self.show_scope(("coll", name))
        elif got is a_rename:
            self._rename_collection(name)
        elif got is a_del:
            self._delete_collection(name)

    def _rename_collection(self, name: str):
        d = NameDialog(self.window(), tr("Rename collection"), tr("Rename"), name, taken=lambda n: self._taken(n, name))
        if d.exec() and d.name and d.name != name:
            showing = self.scope == ("coll", name)
            if showing:                         # before the library says it changed, so the list keeps showing it
                self.scope = self.shelf.current = ("coll", d.name)
            if not self.library.rename_collection(name, d.name) and showing:
                self.scope = self.shelf.current = ("coll", name)
            self.refresh()

    def _delete_collection(self, name: str):
        files, at = self.library.delete_collection(name)

        def undo():
            back = self.library.restore_collection(name, files, at)
            self.show_scope(("coll", back))

        self.notify(tr("Deleted the collection {name}. The clips in it are still here.", name=name), "info", tr("Undo"), undo)

    def _show_all(self):
        self.search.clear()
        self.starred.setChecked(False)
        self.filter.set_current(0)
        if self.scope != ("all",):
            self.show_scope(("all",))
        self.refresh()

    def _selection(self):
        pass

    # ---------------------------------------------------------------- opening
    def open(self, path: str):
        if not os.path.exists(path):
            self.notify(tr("That file isn't there any more."), "warn")
            return
        self.stack.setCurrentWidget(self.editor)
        self.editor.load(path)
        self.editor.setFocus()

    def show_grid(self):
        self.editor.unload()
        self.stack.setCurrentWidget(self.grid_page)
        self.grid.setFocus()

    # ---------------------------------------------------------------- actions
    def _menu(self, pos):
        it = self.grid.itemAt(pos)
        if it is None:
            return
        if not it.isSelected():
            self.grid.clearSelection()
            it.setSelected(True)
        self.menu_for(self.grid.paths(), it.data(Qt.ItemDataRole.UserRole), self.grid.viewport().mapToGlobal(pos),
                      here=True)

    def menu_for_path(self, path: str, at):
        """The same menu for a clip shown elsewhere (the Capture page's Latest)."""
        item = self.library.get(path)
        if item is not None and path not in self.pending:
            self.menu_for([path], item, at)

    def menu_for(self, paths: list[str], item, at, here: bool = False):
        """here: from the cards (so "Remove from" the collection being shown makes sense)."""
        one = len(paths) == 1
        m = QMenu(self)
        a_open = m.addAction(theme.icon("play"), tr("Open"))
        a_open.setEnabled(one)
        a_folder = m.addAction(theme.icon("folder"), tr("Show in folder"))
        a_phone = m.addAction(theme.icon("phone"), tr("Send to your phone…"))
        a_phone.setEnabled(one)
        k = lambda key: "\t" + hotkeys.tip(self.s, key) if self.s[key] else ""   # noqa: E731
        a_copy = m.addAction(theme.icon("copy"), tr("Copy") + ("" if one else f" {len(paths)} files") + k("key_clips_copy"))
        video = one and item.kind not in ("screenshot", "audio") and item.ext != ".gif"
        a_discord = m.addAction(theme.icon("copy"), tr("Copy for Discord"))
        a_discord.setToolTip(tr("A copy small enough for Discord, in H.264 with one sound track, so it plays on phones "
                                "too; copied, to paste in a chat"))
        a_discord.setVisible(video)
        a_discord.setEnabled(video and not self.batch.busy and not self._batch)
        apple = [p for p in paths if p not in self.pending and exporter.needs_apple_tag(p)]
        a_apple = m.addAction(theme.icon("phone"), tr("Make playable on iPhones and Macs") if len(apple) < 2 else
                              tr("Make {count} playable on iPhones and Macs", count=len(apple)))
        a_apple.setToolTip(tr("HEVC marked the way Apple's players need: nothing is encoded again, nothing about the "
                              "picture or sound changes"))
        a_apple.setVisible(bool(apple))
        a_apple.setEnabled(bool(apple) and not self._retagging)
        joinable = self._joinable(paths)
        a_join = m.addAction(theme.icon("join"), tr("Join into one video") if len(joinable) < 2 else
                             tr("Join {count} into one video", count=len(joinable)))
        a_join.setEnabled(len(joinable) >= 2 and not self.joiner.busy)
        a_fade = m.addAction(theme.icon("join"), tr("Join, fading from one into the next"))
        a_fade.setEnabled(len(joinable) >= 2 and not self.joiner.busy)
        a_fade.setVisible(len(joinable) >= 2)
        saveable = self._saveable(paths)
        save_menu = m.addMenu(theme.icon("export"), tr("Save each") if len(saveable) > 1 else tr("Save as"))
        save_menu.setEnabled(bool(saveable) and not self.batch.busy and not self._batch)
        save_acts = {}
        for key in ("share", "high", "gif", "audio"):
            title = exporter.PRESETS[key][0]
            if key == "share":
                title += f": {exporter.TARGET.get(self.s['export_target'], exporter.TARGETS[0]).name}"
            elif key == "audio":
                title += f": {dict(exporter.AUDIO_FORMATS).get(self.s['export_audio_format'], tr('MP3'))}"
            save_acts[save_menu.addAction(title)] = key
        m.addSeparator()
        a_star = m.addAction(theme.icon("star"), tr("Remove the star") if item.starred else tr("Star"))
        a_rename = m.addAction(theme.icon("rename"), tr("Rename…") + k("key_clips_rename"))
        a_rename.setEnabled(one)
        coll_menu = m.addMenu(theme.icon("layers"), tr("Add to collection"))
        keys = {os.path.normcase(os.path.normpath(p)) for p in paths}
        coll_acts = {}
        for name in self.library.collections():
            a = coll_menu.addAction(name)
            a.setCheckable(True)
            a.setChecked(keys <= self.library.collection(name))     # all of them in it: choosing it takes them out
            coll_acts[a] = name
        if coll_acts:
            coll_menu.addSeparator()
        a_new = coll_menu.addAction(theme.icon("add"), tr("New collection…"))
        a_out = None
        if here and self.scope[0] == "coll" and keys & self.library.collection(self.scope[1]):
            a_out = m.addAction(theme.icon("minus"), tr("Remove from {scope}", scope=self.scope[1]))
        m.addSeparator()
        a_del = m.addAction(theme.icon("delete"), tr("Delete") + ("" if one else f" {len(paths)} items") + k("key_clips_delete"))
        m.aboutToShow.connect(lambda: theme.round_popup(m))
        got = m.exec(at)
        if got is a_open:
            self.goOpen.emit(item.path)
        elif got is a_folder:
            show_in_folder(item.path)
        elif got is a_phone:
            self.send_to_phone(item)
        elif got is a_copy:
            self._copy(paths)
        elif got is a_discord:
            self.copy_for_discord(item)
        elif got is a_apple:
            self.make_apple_playable(apple)
        elif got is a_join:
            self._join(joinable)
        elif got is a_fade:
            self._join(joinable, fade=0.5)
        elif got in save_acts:
            self._save_each(saveable, save_acts[got])
        elif got is a_star:
            for p in paths:
                self.library.set_star(p, not item.starred)
        elif got is a_rename:
            self._rename(item.path)
        elif got in coll_acts:
            name = coll_acts[got]
            if keys <= self.library.collection(name):
                self._take_out(name, paths)
            else:
                self._add_to(name, paths)
        elif got is a_new:
            self._new_collection(paths)
        elif got is not None and got is a_out:
            self._take_out(self.scope[1], paths)
        elif got is a_del:
            self.delete(paths)

    # ---------------------------------------------------------------- joining
    def _joinable(self, paths: list[str]) -> list:
        """The chosen videos (not screenshots, sound or GIFs), oldest first: the order they were made in."""
        items = [self.library.get(p) for p in paths]
        items = [i for i in items if i is not None and i.kind not in ("screenshot", "audio") and i.ext != ".gif"]
        return sorted(items, key=lambda i: i.created)

    def _join(self, items: list, fade: float = 0.0):
        if len(items) < 2 or self.joiner.busy:
            return
        self._joining = len(items)
        self.count.setText(tr("Joining {count} videos…", count=len(items)))
        self.joiner.start_join(items, exporter.join_path(items[0].path), fade)

    # ---------------------------------------------------------------- saving several at once
    def _saveable(self, paths: list[str]) -> list:
        items = [self.library.get(p) for p in paths]
        return [i for i in items if i is not None and i.kind != "screenshot" and i.ext != ".gif" and i.duration > 0]

    def _batch_job(self, it, preset: str) -> exporter.Job:
        """The whole clip, saved the way chosen last in the editor (its own shape and speed: as it is)."""
        s = self.s
        titles = edit_titles(it)
        sound = "t:0" if preset == "audio" and len(titles) > 1 else "all"
        edit = edits.Edit(loud=bool(s["export_loud"]), fade=float(s["export_fade"] or 0.0),
                          fade_picture=bool(s["export_fade_picture"]), codec=s["export_codec"] or "h264",
                          short=int(s["export_short"] or 0), fps=int(s["export_fps"] or 0))
        return exporter.Job(it.path, 0.0, it.duration, preset, int(s["export_mb"] or 20), sound, titles,
                            it.width, it.height, it.fps or 60.0, target=s["export_target"] or "discord",
                            gif_width=int(s["gif_width"] or 480), gif_fps=int(s["gif_fps"] or 15), hdr=bool(it.hdr),
                            audio_format=s["export_audio_format"] or "mp3", edit=edit)

    def _save_each(self, items: list, preset: str):
        if not items or self.batch.busy or self._batch:
            return
        if preset != "audio":
            items = [i for i in items if i.kind != "audio"]
            if not items:
                self.notify(tr("Sound files have no picture: choose Sound only for them."), "warn")
                return
        jobs, skipped = [], []
        for it in items:
            job = self._batch_job(it, preset)
            if preset not in ("copy", "audio") and isinstance(exporter.plan(job), str):
                skipped.append(it.title)            # too long for the size limit
            else:
                jobs.append(job)
        if skipped:
            self.notify(trn("1 clip is too long to fit {name}'s size: open it to save a shorter part.", "{n} clips are too long to fit {name}'s size: open them to save shorter parts.", len(skipped), name=exporter.TARGET.get(self.s['export_target'], exporter.TARGETS[0]).name), "warn")
        if not jobs:
            return
        self._batch, self._batch_n, self._batch_saved, self._batch_failed = jobs, len(jobs), [], 0
        self._batch_next()

    def copy_for_discord(self, item):
        """The whole clip saved For sharing to Discord (your Nitro's size if that's chosen), one sound track (the first:
        PC sound and microphone together), then copied: Discord's phone apps may not play HEVC or AV1, and a phone
        plays one track anyway."""
        if item is None or self.batch.busy or self._batch:
            return
        job = self._batch_job(item, "share")
        tgt = self.s["export_target"]
        job.target = tgt if tgt in ("discord", "nitro_basic", "nitro") else "discord"
        if len(job.tracks or []) > 1:
            job.sound = "t:0"
        if isinstance(exporter.plan(job), str):
            self.notify(tr("{title} is too long for {name}'s size: open it to save a shorter part.", title=item.title,
                           name=job.tgt.name), "warn")
            return
        self._for_discord = True
        self._batch, self._batch_n, self._batch_saved, self._batch_failed = [job], 1, [], 0
        self._batch_next()

    def make_apple_playable(self, paths: list[str]):
        """HEVC clips marked hvc1 in place (as FFmpeg left them, hev1, earlier versions saved them): copied as they are, one after
        another, on a worker thread."""
        if not paths or self._retagging:
            return
        self._retagging = True
        n = len(paths)
        ed = self.editor.item
        if ed is not None and ed.path in paths and self.stack.currentWidget() is not self.editor:
            self.editor.unload()                # the player still holds the last clip opened: let it go first
        self.count.setText(trn("Changing {n} clip…", "Changing {n} clips…", n))

        def work():
            failed = [p for p in paths if exporter.retag_for_apple(p)]

            def done():
                self._retagging = False
                self.refresh()
                if not failed:
                    self.notify(trn("Done: it plays on iPhones and Macs now. Nothing about the picture or sound changed.",
                                    "Done: they play on iPhones and Macs now. Nothing about the picture or sound changed.",
                                    n), "good")
                else:
                    self.notify(trn("{n} clip couldn't be changed: it may be open in the editor or another program.",
                                    "{n} clips couldn't be changed: they may be open in the editor or another program.",
                                    len(failed)), "warn")
            self._later.emit(done)
        threading.Thread(target=work, daemon=True).start()

    def _batch_next(self):
        if not self._batch:
            saved, failed = self._batch_saved, self._batch_failed
            self._batch_n = 0
            self.refresh()
            if self._for_discord:
                self._for_discord = False
                if saved:
                    copy_file(saved[:1])
                    first = saved[0]
                    self.notify(tr("Ready for Discord: paste it in a chat (Ctrl+V). It's H.264 with one sound track, so "
                                   "it plays on phones too."), "good", tr("Show"), lambda: show_in_folder(first))
                elif failed:
                    self.notify(tr("The copy for Discord couldn't be made."), "bad")
                return
            if saved:
                first = saved[0]
                self.notify(trn("Saved {n} file", "Saved {n} files", len(saved))
                            + (tr("; {failed} couldn't be saved", failed=failed) if failed else "") + ".",
                            "good" if not failed else "warn", tr("Show"), lambda: show_in_folder(first))
            elif failed:
                self.notify(tr("They couldn't be saved."), "bad")
            return
        job = self._batch.pop(0)
        self._batch_progress(0.0)
        self.batch.start(job)

    def _batch_progress(self, f: float):
        if self._batch_n:
            k = self._batch_n - len(self._batch)
            self.count.setText(tr("Saving {k} of {batch_n}…  {number} %", k=k, batch_n=self._batch_n, number=int(f * 100)))

    def _batch_one(self, ok: bool, path: str, msg: str):
        if ok:
            for p in (self.batch.saved or [path]):
                self._batch_saved.append(p)
                self.library.add(p)
        elif msg != "Cancelled.":
            self._batch_failed += 1
        else:
            self._batch.clear()
        self._batch_next()

    def _join_progress(self, f: float):
        if self._joining:
            self.count.setText(tr("Joining {joining} videos…  {number} %", joining=self._joining, number=int(f * 100)))

    def _joined(self, ok: bool, path: str, how: str):
        self._joining = 0
        self.refresh()
        if ok:
            self.library.add(path)
            self.notify(tr("Joined into one video, {how}.", how=how), "good", tr("Open"), lambda: self.open(path))
        else:
            self.notify(tr("They couldn't be joined. {how}", how=how).strip(), "bad")

    def send_to_phone(self, item):
        phone.send(self.window(), item.path, item.thumb)

    def _copy(self, paths: list[str]):
        if paths:
            copy_file(paths)
            self.notify((tr("Copied") if len(paths) == 1 else tr("{count} files copied", count=len(paths))) + tr(". Paste in a chat or a folder."), "good")

    def _rename_selected(self):
        paths = self.grid.paths()
        if len(paths) == 1:
            self._rename(paths[0])

    def _rename(self, path: str):
        d = RenameDialog(self.window(), path)
        if d.exec() and d.new_path:
            if rename_file(self.library, path, d.new_path):
                self.library.scan()
            else:
                self.notify(tr("It couldn't be renamed. Is it open in another program?"), "bad")

    def delete(self, paths: list[str]):
        """Gone from the list at once; to the Recycle Bin a few seconds later, unless Undo is pressed."""
        if not paths:
            return
        if self.stack.currentWidget() is self.editor and self.editor.item and self.editor.item.path in paths:
            self.show_grid()
        now = time.monotonic()
        batch = list(paths)
        for p in batch:
            self.pending[p] = now
        self.refresh()
        self.pendingChanged.emit()
        what = trn("1 item deleted", "{n} items deleted", len(batch))
        self.notify(what, "info", tr("Undo"), lambda: self._undo(batch))
        self._flush_timer.start()

    def _undo(self, batch: list[str]):
        for p in batch:
            self.pending.pop(p, None)
        self.refresh()
        self.pendingChanged.emit()

    def flush_deletes(self):
        from PySide6.QtCore import QFile
        failed = 0
        for p in list(self.pending):
            ok = QFile.moveToTrash(p)
            ok = ok[0] if isinstance(ok, tuple) else ok
            if ok:
                for side in lib.notes_of(p):
                    try:
                        os.remove(side)
                    except OSError:
                        pass
                self.library.remove(p)
            else:
                failed += 1
            self.pending.pop(p, None)
        if failed:
            self.notify(trn("{n} item couldn't be deleted. Is it open in another program?",
                            "{n} items couldn't be deleted. Is it open in another program?", failed), "bad")
            self.library.scan()

    def shutdown(self):
        self.flush_deletes()
        self.joiner.cancel()
        self._batch.clear()
        self.batch.cancel()
        self.editor.shutdown()
