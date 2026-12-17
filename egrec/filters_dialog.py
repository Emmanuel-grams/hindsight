"""The Filters window of a sound going in (like OBS's): its filters in order, each switched on or off, its settings,
and the sound as it comes out of them. Every change is heard at once in what's recorded: nothing restarts."""
from __future__ import annotations

from PySide6.QtCore import QMimeData, QSize, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QDialog, QDoubleSpinBox, QFrame, QHBoxLayout, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QSlider, QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from . import audio, edits
from . import eg_theme as theme
from . import filters as F
from .widgets import LevelMeter, accent_button, button, hline
from .i18n import tr

_open: dict[str, "FiltersDialog"] = {}


def add_menu(parent: QWidget, pick) -> QMenu:
    """The kinds of filter, for a + button: pick(kind) when one is chosen."""
    m = QMenu(parent)
    m.setToolTipsVisible(True)
    for kind in F.MENU:
        k = F.KINDS[kind]
        a = m.addAction(theme.icon(k.glyph, "dim"), k.name)
        a.setToolTip(k.about)
        a.triggered.connect(lambda _=False, kind=kind: pick(kind))
    return m


def add_filter(parent, settings, engine, source: str, title: str, kind: str):
    """A new filter at the end of the source's chain, its window opened on it."""
    chain = F.chain(settings, source)
    f = F.new(kind, chain)
    F.set_chain(settings, source, chain + [f])
    open_filters(parent, settings, engine, source, title, select=f["id"])


def open_filters(parent, settings, engine, source: str, title: str, select: int | None = None):
    d = _open.get(source)
    if d is None:
        d = _open[source] = FiltersDialog(parent.window() if parent is not None else None, settings, engine, source, title)
        d.finished.connect(lambda _=0, s=source: _open.pop(s, None))
        d.show()
    else:
        d.reload()
        d.showNormal()
        d.raise_()
        d.activateWindow()
    if select is not None:
        d.select(select)
    return d


def has_copied() -> bool:
    md = QApplication.clipboard().mimeData()
    return md is not None and md.hasFormat(F.MIME)


def copy_filters(settings, source: str):
    md = QMimeData()
    chain = F.chain(settings, source)
    md.setData(F.MIME, F.to_clipboard(chain))
    md.setText("\n".join(f"{f['name']}{'' if f['on'] else ' (off)'}" for f in chain))
    QApplication.clipboard().setMimeData(md)


def paste_filters(settings, source: str) -> int:
    """The copied filters added after the source's own; how many."""
    md = QApplication.clipboard().mimeData()
    got = F.from_clipboard(bytes(md.data(F.MIME))) if md is not None and md.hasFormat(F.MIME) else []
    if got:
        F.set_chain(settings, source, F.chain(settings, source) + got)
    return len(got)


def more_menu(parent: QWidget, settings, engine, source: str, title: str, extra=()) -> QMenu:
    """A sound's ⋯ menu: its filters (open, copy, paste), then what the caller adds: [(text, glyph, slot)]."""
    m = QMenu(parent)
    n = len(F.chain(settings, source))
    m.addAction(theme.icon("filter", "dim"), tr("Filters…") if not n else tr("Filters ({n})…", n=n),
                lambda: open_filters(parent, settings, engine, source, title))
    m.addSeparator()
    a = m.addAction(theme.icon("copy", "dim"), tr("Copy filters"), lambda: copy_filters(settings, source))
    a.setEnabled(n > 0)
    a = m.addAction(theme.icon("paste", "dim"), tr("Paste filters"), lambda: paste_filters(settings, source))
    a.setEnabled(has_copied())
    if extra:
        m.addSeparator()
        for text, glyph, slot in extra:
            m.addAction(theme.icon(glyph, "dim"), text, slot)
    return m


class ParamRow(QWidget):
    """One setting: its name, a slider and the number (typed or stepped), with its unit."""

    def __init__(self, p: F.Param, changed):
        super().__init__()
        self.p, self.changed = p, changed
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.name = theme.label(p.label, "Body")
        self.name.setFixedWidth(130)
        if p.tip:
            self.name.setToolTip(p.tip)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(round(p.lo / p.step), round(p.hi / p.step))
        self.slider.setAccessibleName(p.label)
        self.spin = QDoubleSpinBox()
        self.spin.setRange(p.lo, p.hi)
        self.spin.setDecimals(p.decimals)
        self.spin.setSingleStep(p.step if p.step >= 1 or p.unit != "Hz" else 10)
        self.spin.setSuffix({":1": ":1", "": ""}.get(p.unit, f" {p.unit}"))
        self.spin.setFixedWidth(96)
        self.spin.setAccessibleName(f"{p.label}, {p.unit}" if p.unit else p.label)
        self.spin.setKeyboardTracking(False)
        lay.addWidget(self.name)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.spin)
        self.slider.valueChanged.connect(lambda v: self._set(v * self.p.step, from_slider=True))
        self.spin.valueChanged.connect(lambda v: self._set(v))

    def set_value(self, v: float):
        for w in (self.slider, self.spin):
            w.blockSignals(True)
        self.slider.setValue(round(v / self.p.step))
        self.spin.setValue(v)
        for w in (self.slider, self.spin):
            w.blockSignals(False)

    def _set(self, v: float, from_slider: bool = False):
        v = round(min(self.p.hi, max(self.p.lo, v)), 4)
        other = self.spin if from_slider else self.slider
        other.blockSignals(True)
        if from_slider:
            self.spin.setValue(v)
        else:
            self.slider.setValue(round(v / self.p.step))
        other.blockSignals(False)
        self.changed(self.p.key, v)


class FiltersDialog(QDialog):
    def __init__(self, parent, settings, engine, source: str, title: str):
        super().__init__(parent, Qt.WindowType.Window | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowCloseButtonHint)
        self.s, self.engine, self.source, self.title = settings, engine, source, title
        self.setWindowTitle(tr("Filters: {title}", title=title))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMinimumSize(720, 440)
        self.resize(780, 480)
        self.chain: list[dict] = F.chain(settings, source)
        self._removed: list[tuple[int, dict]] = []       # for undo
        self._editing = False
        self.rows: dict[str, ParamRow] = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        lay.addWidget(theme.label(tr("Filters on {title}", title=title), "Subtitle"))
        intro = theme.label(tr("They change the sound as it's recorded, top to bottom, before its volume. Changes are heard "
                            "at once; instant replay goes on."), "Body", "dim")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        body = QHBoxLayout()
        body.setSpacing(16)
        # the list and its buttons in one frame: a column that reads as the list even while it's empty
        column = QFrame()
        column.setObjectName("card")
        column.setFixedWidth(240)
        left = QVBoxLayout(column)
        left.setContentsMargins(6, 6, 6, 6)
        left.setSpacing(4)
        self.list = QListWidget()
        self.list.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list.setAccessibleName(tr("Filters on {title}", title=title))
        self.list.setToolTip(tr("Drag to change the order. Untick one to switch it off for now."))
        self.list.currentRowChanged.connect(self._selected)
        self.list.itemChanged.connect(self._ticked)
        self.list.model().rowsMoved.connect(self._moved)
        left.addWidget(self.list, 1)
        bar = QHBoxLayout()
        bar.setSpacing(4)
        self.add_btn = theme.icon_button("add", tr("Add a filter"), 14)
        self.add_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.add_btn.setMenu(add_menu(self, self._add))
        self.remove_btn = theme.icon_button("minus", tr("Remove the filter (Delete)"), 14)
        self.up_btn = theme.icon_button("up", tr("Move it up (Alt+Up)"), 14)
        self.down_btn = theme.icon_button("down", tr("Move it down (Alt+Down)"), 14)
        for b in (self.add_btn, self.remove_btn, self.up_btn, self.down_btn):
            bar.addWidget(b)
        bar.addStretch(1)
        left.addWidget(hline())
        left.addLayout(bar)
        self.remove_btn.clicked.connect(self._remove)
        self.up_btn.clicked.connect(lambda: self._move(-1))
        self.down_btn.clicked.connect(lambda: self._move(1))
        body.addWidget(column)

        self.pages = QStackedWidget()
        # nothing yet
        empty = QWidget()
        el = QVBoxLayout(empty)
        el.setContentsMargins(0, 0, 0, 0)
        el.setSpacing(8)
        el.addStretch(2)                            # in the middle of the space, a little above (where eyes go)
        el.addWidget(theme.label(tr("No filters yet"), "Subtitle"), 0, Qt.AlignmentFlag.AlignHCenter)
        hint = theme.label(tr("Noise suppression, a noise gate, a compressor, an equalizer and more: as many as you like, "
                           "in the order you choose."), "Body", "dim")
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        hint.setMaximumWidth(380)                   # short lines read better than one across the whole pane
        middle = QHBoxLayout()                      # (not an alignment: a wrapped label given one loses its height)
        middle.addStretch(1)
        middle.addWidget(hint, 100)
        middle.addStretch(1)
        el.addLayout(middle)
        first = accent_button(tr("Add a filter"))
        first.setMenu(add_menu(self, self._add))
        el.addSpacing(6)
        el.addWidget(first, 0, Qt.AlignmentFlag.AlignHCenter)
        el.addStretch(3)
        self.pages.addWidget(empty)
        # one filter's settings
        edit = QWidget()
        self.form = QVBoxLayout(edit)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.kind_icon = theme.label("")
        self.kind_icon.setFixedSize(18, 18)
        self.name = QLineEdit()
        self.name.setAccessibleName(tr("The filter's name"))
        self.name.setMaxLength(60)
        self.name.textEdited.connect(self._named)
        top.addWidget(self.kind_icon)
        top.addWidget(self.name, 1)
        self.form.addLayout(top)
        self.about = theme.label("", "Body", "dim")
        self.about.setWordWrap(True)
        self.form.addWidget(self.about)
        self.params = QVBoxLayout()
        self.params.setSpacing(8)
        self.form.addSpacing(4)
        self.form.addLayout(self.params)
        self.form.addStretch(1)
        reset = QHBoxLayout()
        reset.addStretch(1)
        self.defaults = button(tr("Back to defaults"))
        self.defaults.clicked.connect(self._defaults)
        reset.addWidget(self.defaults)
        self.form.addLayout(reset)
        self.pages.addWidget(edit)
        body.addWidget(self.pages, 1)
        lay.addLayout(body, 1)

        self.undo_bar = QFrame()
        self.undo_bar.setObjectName("tile")
        ub = QHBoxLayout(self.undo_bar)
        ub.setContentsMargins(12, 6, 6, 6)
        self.undo_text = theme.label("", "Body")
        ub.addWidget(self.undo_text, 1)
        undo = button(tr("Undo"))
        undo.clicked.connect(self._undo)
        ub.addWidget(undo)
        self.undo_bar.hide()
        lay.addWidget(self.undo_bar)

        self.note = theme.label("", "Caption", "dim")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        foot = QHBoxLayout()
        foot.setSpacing(10)
        self.meter_name = theme.label(tr("After the filters"), "Caption", "dim")
        self.meter = LevelMeter(channels=2, compact=True)
        self.meter.setAccessibleName(tr("{title} after the filters", title=title))
        self.meter.setFixedWidth(260)
        foot.addWidget(self.meter_name)
        foot.addWidget(self.meter)
        foot.addStretch(1)
        close = button(tr("Close"))
        close.clicked.connect(self.close)
        foot.addWidget(close)
        lay.addLayout(foot)

        QShortcut(QKeySequence.StandardKey.Delete, self.list, self._remove, context=Qt.ShortcutContext.WidgetShortcut)
        QShortcut(QKeySequence.StandardKey.Undo, self, self._undo)
        QShortcut(QKeySequence("Alt+Up"), self, lambda: self._move(-1))
        QShortcut(QKeySequence("Alt+Down"), self, lambda: self._move(1))
        self._meter_timer = QTimer(self, interval=50, timeout=self._levels)
        settings.changed.connect(self._setting_changed)
        theme.notifier.changed.connect(self._paint_icon)
        self._fill(select=None)
        self._notes()
        if not audio.filters_possible():
            for w in (self.list, self.add_btn, self.pages):
                w.setEnabled(False)
            self.note.setText(tr("The sound helper is too old for filters. Run setup.ps1 again."))

    # ---------------------------------------------------------------- the list
    def _fill(self, select: int | None):
        cur = select if select is not None else self._current_id()
        self.list.blockSignals(True)
        self.list.clear()
        for f in self.chain:
            it = QListWidgetItem(theme.icon(F.KINDS[f["kind"]].glyph, "dim"), f["name"])
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsDragEnabled)
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsDropEnabled)
            it.setCheckState(Qt.CheckState.Checked if f["on"] else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, f["id"])
            it.setToolTip(f"{F.KINDS[f['kind']].name}{'' if f['on'] else ' (off)'}")
            self.list.addItem(it)
        self.list.blockSignals(False)
        row = next((i for i, f in enumerate(self.chain) if f["id"] == cur), 0 if self.chain else -1)
        self.list.setCurrentRow(row)
        self._selected(row)

    def _current_id(self) -> int | None:
        it = self.list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else None

    def _current(self) -> dict | None:
        fid = self._current_id()
        return next((f for f in self.chain if f["id"] == fid), None)

    def select(self, fid: int):
        row = next((i for i, f in enumerate(self.chain) if f["id"] == fid), -1)
        if row >= 0:
            self.list.setCurrentRow(row)
            self.list.setFocus()

    def reload(self):
        got = F.chain(self.s, self.source)
        if got != self.chain:
            self.chain = got
            self._fill(select=None)

    def _save(self):
        self._editing = True
        F.set_chain(self.s, self.source, self.chain)
        self._editing = False
        self._notes()

    def _setting_changed(self, key: str):
        if key == "sound_filters" and not self._editing:
            self.reload()                                # pasted from the Capture page's ⋯ meanwhile
        elif key.startswith("mic_"):
            self._notes()

    def _selected(self, row: int):
        f = self.chain[row] if 0 <= row < len(self.chain) else None
        self.pages.setCurrentIndex(0 if f is None else 1)
        for b in (self.remove_btn, self.up_btn, self.down_btn):
            b.setEnabled(f is not None)
        if f is None:
            return
        self.up_btn.setEnabled(row > 0)
        self.down_btn.setEnabled(row < len(self.chain) - 1)
        kind = F.KINDS[f["kind"]]
        self.name.setText(f["name"])
        self.about.setText(kind.about)
        self._paint_icon()
        while self.params.count():
            w = self.params.takeAt(0).widget()
            if w is not None:
                w.hide()                                # (gone now; deleted when the event loop comes round)
                w.deleteLater()
        self.rows = {}
        for p in kind.params:
            r = ParamRow(p, self._value)
            r.set_value(f["values"][p.key])
            self.params.addWidget(r)
            self.rows[p.key] = r
        if not kind.params:
            self.params.addWidget(theme.label(tr("Nothing to set: it's on or off."), "Body", "dim"))
        self.defaults.setVisible(bool(kind.params))

    def _paint_icon(self):
        f = self._current()
        if f is not None:
            self.kind_icon.setPixmap(theme.icon(F.KINDS[f["kind"]].glyph, "accent").pixmap(18, 18))

    # ---------------------------------------------------------------- changes
    def _add(self, kind: str):
        f = F.new(kind, self.chain)
        self.chain.append(f)
        self._save()
        self._fill(select=f["id"])
        self.list.setFocus()

    def _value(self, key: str, v: float):
        f = self._current()
        if f is not None:
            f["values"][key] = v
            self._save()

    def _named(self, text: str):
        f = self._current()
        if f is None:
            return
        f["name"] = text.strip() or F.KINDS[f["kind"]].name
        it = self.list.currentItem()
        if it is not None:
            self.list.blockSignals(True)
            it.setText(f["name"])
            self.list.blockSignals(False)
        self._save()

    def _ticked(self, it: QListWidgetItem):
        fid = it.data(Qt.ItemDataRole.UserRole)
        for f in self.chain:
            if f["id"] == fid:
                f["on"] = it.checkState() == Qt.CheckState.Checked
                it.setToolTip(f"{F.KINDS[f['kind']].name}{'' if f['on'] else ' (off)'}")
        self._save()

    def _moved(self, *_):
        ids = [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())]
        by_id = {f["id"]: f for f in self.chain}
        self.chain = [by_id[i] for i in ids if i in by_id]
        self._save()
        QTimer.singleShot(0, lambda: self._selected(self.list.currentRow()))

    def _move(self, d: int):
        row = self.list.currentRow()
        to = row + d
        if not (0 <= row < len(self.chain) and 0 <= to < len(self.chain)):
            return
        self.chain.insert(to, self.chain.pop(row))
        self._save()
        self._fill(select=self.chain[to]["id"])

    def _remove(self):
        row = self.list.currentRow()
        if not 0 <= row < len(self.chain):
            return
        f = self.chain.pop(row)
        self._removed.append((row, f))
        self._save()
        self._fill(select=self.chain[min(row, len(self.chain) - 1)]["id"] if self.chain else None)
        self.undo_text.setText(tr("“{f}” removed.", f=f['name']))
        self.undo_bar.show()

    def _undo(self):
        if not self._removed:
            return
        row, f = self._removed.pop()
        self.chain.insert(min(row, len(self.chain)), f)
        self._save()
        self._fill(select=f["id"])
        self.undo_bar.setVisible(bool(self._removed))
        if self._removed:
            self.undo_text.setText(tr("“{removed}” removed.", removed=self._removed[-1][1]['name']))

    def _defaults(self):
        f = self._current()
        if f is None:
            return
        f["values"] = {p.key: p.default for p in F.KINDS[f["kind"]].params}
        for key, r in self.rows.items():
            r.set_value(f["values"][key])
        self._save()

    # ---------------------------------------------------------------- what it says, and the meter
    def _notes(self):
        notes = []
        late = F.late_ms(self.chain)
        if late:
            notes.append(tr("Noise suppression gives the sound out about {ms} ms late; it's put back where it belongs, "
                            "so it stays in time with the picture.", ms=round(late)))
        if self.source == "mic":
            mine = [edits.CLEAN_NAME[k] for k in edits.voice_keys(self.s)]
            if mine:
                notes.append(tr("Also on, after these: {capitalize} (Settings › Microphone).", capitalize=', '.join(mine).lower().capitalize()))
        if self.source.startswith("app:") and any(f["on"] for f in self.chain):
            notes.append(tr("Its sound is mixed by Hindsight so it can be filtered. While it is, Windows' own sounds "
                         "(notifications) are left out of PC sound."))
        self.note.setText(" ".join(notes))
        self.note.setVisible(bool(notes) or not audio.filters_possible())

    def _levels(self):
        got = self.engine.filter_levels(self.source, 1) if self.engine is not None else None
        if got is None:
            if self.meter.active:
                self.meter.clear()
            running = self.engine is not None and self.engine.session is not None
            on = any(f["on"] for f in self.chain)
            self.meter_name.setText(tr("After the filters") if running and on else
                                    tr("No filters on") if running else tr("Shown while instant replay or a recording runs"))
            return
        self.meter_name.setText(tr("After the filters"))
        self.meter.set_levels(got.peak, got.rms, got.clipped)

    def showEvent(self, e):
        super().showEvent(e)
        theme.set_caption_colour(self)
        self._meter_timer.start()

    def hideEvent(self, e):
        self._meter_timer.stop()
        super().hideEvent(e)

    def closeEvent(self, e):
        self._meter_timer.stop()
        try:
            self.s.changed.disconnect(self._setting_changed)
            theme.notifier.changed.disconnect(self._paint_icon)
        except (RuntimeError, TypeError):
            pass
        super().closeEvent(e)

    def sizeHint(self):
        return QSize(780, 480)
