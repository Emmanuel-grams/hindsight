"""The Clips page's left column: everything, the clips of each game, and collections of your own (a clip can be in
several). Clips dragged onto a collection go in it; right-click a collection to rename or delete it. Also the small
dialog that names a collection."""
from __future__ import annotations

import os

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QFrame, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem,
                               QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

from . import eg_theme as theme
from .widgets import accent_button, button
from .i18n import tr

KIND = Qt.ItemDataRole.UserRole             # ("all",) | ("game", key) | ("coll", name) | ("new",) | None: a heading
COUNT = Qt.ItemDataRole.UserRole + 1
ICON = Qt.ItemDataRole.UserRole + 2
ROW_H, HEAD_H = 32, 30
WIDTH = 212


class _Rows(QStyledItemDelegate):
    def __init__(self, shelf: "Shelf"):
        super().__init__(shelf)
        self.shelf = shelf

    def sizeHint(self, option, index):
        return QSize(WIDTH - 16, HEAD_H if index.data(KIND) is None else ROW_H)

    def paint(self, p: QPainter, option, index):
        k = theme.tokens()
        kind = index.data(KIND)
        r = QRectF(option.rect).adjusted(8, 1, -8, -1)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if kind is None:                                    # a heading
            f = theme.font("Caption")
            p.setFont(f)
            p.setPen(QPen(k.text2, 1))
            p.drawText(r.adjusted(10, 0, 0, -4), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom),
                       index.data(Qt.ItemDataRole.DisplayRole))
            p.restore()
            return
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        target = self.shelf.drop_row == index.row()
        if selected or hover or target:
            p.setPen(QPen(k.accent, 1.5) if target else Qt.PenStyle.NoPen)
            p.setBrush(k.accentSoft if selected or target else theme.alpha(k.text, .06))
            p.drawRoundedRect(r, 6, 6)
        if option.state & QStyle.StateFlag.State_HasFocus and self.shelf.hasFocus() and \
                self.shelf.focus_seen:
            p.setPen(QPen(k.accent, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 6, 6)
        ic = index.data(ICON)
        x = r.left() + 10
        if ic:
            role = "accent" if selected else "dim"
            theme.icon(ic, role).paint(p, QRect(int(x), int(r.center().y() - 8), 16, 16))
            x += 26
        n = index.data(COUNT)
        count = "" if n is None else str(n)
        f = theme.font("Caption")
        p.setFont(f)
        cw = p.fontMetrics().horizontalAdvance(count) + 4 if count else 0
        if count:
            p.setPen(QPen(k.text2, 1))
            p.drawText(QRectF(r.right() - 10 - cw, r.top(), cw, r.height()),
                       int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), count)
        p.setFont(theme.font("Body"))
        p.setPen(QPen(k.accentText if kind == ("new",) else k.text, 1))
        text = p.fontMetrics().elidedText(index.data(Qt.ItemDataRole.DisplayRole), Qt.TextElideMode.ElideRight,
                                          int(r.right() - 14 - cw - x))
        p.drawText(QRectF(x, r.top(), r.right() - x, r.height()),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), text)
        p.restore()


class Shelf(QListWidget):
    picked = Signal(object)                 # what to show: ("all",) | ("game", key) | ("coll", name)
    dropped = Signal(str, list)             # files dropped on a collection: its name, the files
    newWanted = Signal(list)                # "New collection" clicked (or files dropped on it): the files to put in
    menuWanted = Signal(str, QPoint)        # a collection right-clicked: its name, where

    def __init__(self):
        super().__init__()
        self.setObjectName("shelf")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.setAccessibleName(tr("Clips to show"))
        self.setItemDelegate(_Rows(self))
        self.setStyleSheet("QListWidget#shelf { background: transparent; border: none; outline: none; }")
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.currentItemChanged.connect(self._chosen)
        self.itemClicked.connect(lambda it: it.data(KIND) == ("new",) and self.newWanted.emit([]))
        self.drop_row = -1
        self.focus_seen = False
        self.current = ("all",)
        self._filling = False

    # what's in it
    def fill(self, total: int, games: list[tuple[str, str, int]], colls: list[tuple[str, int]]):
        """games: (key, name, how many); colls: (name, how many). What was chosen stays chosen while it's there."""
        self._filling = True
        self.clear()

        def row(text: str, kind, count=None, icon: str = ""):
            it = QListWidgetItem(text)
            it.setData(KIND, kind)
            it.setData(COUNT, count)
            it.setData(ICON, icon)
            if kind is None:
                it.setFlags(Qt.ItemFlag.NoItemFlags)
            else:
                it.setData(Qt.ItemDataRole.AccessibleTextRole, text if count is None else f"{text}, {count}")
            self.addItem(it)
            return it

        row(tr("Everything"), ("all",), total, "grid")
        if games:
            row(tr("Games"), None)
            for key, name, n in games:
                row(name, ("game", key), n, "game")
        row(tr("Collections"), None)
        for name, n in colls:
            row(name, ("coll", name), n, "layers")
        row(tr("New collection"), ("new",), None, "add")
        want = self.current
        pick = next((i for i in range(self.count()) if self.item(i).data(KIND) == want), 0)
        self.setCurrentRow(pick)
        self.current = self.item(pick).data(KIND)
        self._filling = False

    def show_scope(self, scope):
        for i in range(self.count()):
            if self.item(i).data(KIND) == scope:
                self.setCurrentRow(i)
                return

    def _chosen(self, it, _old):
        if self._filling or it is None:
            return
        kind = it.data(KIND)
        if kind == ("new",):
            prev = next((i for i in range(self.count()) if self.item(i).data(KIND) == self.current), 0)
            self._filling = True
            self.setCurrentRow(prev)
            self._filling = False
            return
        if kind is not None and kind != self.current:
            self.current = kind
            self.picked.emit(kind)

    def _menu(self, pos):
        it = self.itemAt(pos)
        if it is not None and isinstance(it.data(KIND), tuple) and it.data(KIND)[0] == "coll":
            self.menuWanted.emit(it.data(KIND)[1], self.viewport().mapToGlobal(pos))

    def keyPressEvent(self, e):
        self.focus_seen = True
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and \
                self.currentItem() is not None and self.currentItem().data(KIND) == ("new",):
            self.newWanted.emit([])
            return
        super().keyPressEvent(e)

    def mousePressEvent(self, e):
        self.focus_seen = False
        super().mousePressEvent(e)

    # clips dropped on a collection
    def _files(self, e) -> list[str]:
        md = e.mimeData()
        return [os.path.normpath(u.toLocalFile()) for u in md.urls() if u.isLocalFile()] if md.hasUrls() else []

    def _target(self, pos) -> int:
        it = self.itemAt(pos)
        kind = it.data(KIND) if it is not None else None
        return self.row(it) if isinstance(kind, tuple) and kind[0] in ("coll", "new") else -1

    def dragEnterEvent(self, e):
        if self._files(e):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        row = self._target(e.position().toPoint())
        if row != self.drop_row:
            self.drop_row = row
            self.viewport().update()
        if row >= 0:
            e.setDropAction(Qt.DropAction.CopyAction)
            e.accept()
        else:
            e.ignore()

    def dragLeaveEvent(self, e):
        self.drop_row = -1
        self.viewport().update()

    def dropEvent(self, e):
        row = self._target(e.position().toPoint())
        files = self._files(e)
        self.drop_row = -1
        self.viewport().update()
        if row < 0 or not files:
            e.ignore()
            return
        e.setDropAction(Qt.DropAction.CopyAction)
        e.accept()
        kind = self.item(row).data(KIND)
        if kind == ("new",):
            self.newWanted.emit(files)
        else:
            self.dropped.emit(kind[1], files)


class ShelfPanel(QWidget):
    """The shelf on the panel colour, with a hairline on its right."""

    def __init__(self, shelf: Shelf):
        super().__init__()
        self.setFixedWidth(WIDTH)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 36, 1, 8)
        lay.addWidget(shelf)

    def paintEvent(self, e):
        k = theme.tokens()
        p = QPainter(self)
        p.fillRect(self.rect(), k.panel)
        p.setPen(QPen(k.line, 1))
        p.drawLine(self.width() - 1, 0, self.width() - 1, self.height())


class NameDialog(QDialog):
    """A name for a collection (a new one, or another for one there is)."""

    def __init__(self, parent, title: str, verb: str, name: str = "", taken=lambda n: False, hint: str = "",
                 taken_text: str = ""):
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowCloseButtonHint)
        self.setWindowTitle(title)
        self.taken = taken
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(theme.label(tr("Name"), "Strong"))
        self.edit = QLineEdit(name)
        self.edit.setMaxLength(60)
        self.edit.setPlaceholderText(hint or tr("Best of, Funny, To post…"))
        self.taken_text = taken_text
        self.edit.setAccessibleName(tr("Name"))
        self.edit.selectAll()
        self.edit.setMinimumWidth(320)
        lay.addWidget(self.edit)
        self.error = theme.label("", "Caption")
        self.error.setProperty("role", "bad")
        self.error.hide()
        lay.addWidget(self.error)
        row = QHBoxLayout()
        row.addStretch(1)
        self.ok = accent_button(verb)
        cancel = button(tr("Cancel"))
        row.addWidget(self.ok)
        row.addWidget(cancel)
        lay.addSpacing(6)
        lay.addLayout(row)
        self.ok.setDefault(True)
        self.ok.clicked.connect(self._check)
        cancel.clicked.connect(self.reject)
        self.edit.textChanged.connect(lambda: self.error.hide())
        self.name = ""

    def showEvent(self, e):
        super().showEvent(e)
        theme.set_caption_colour(self)

    def _check(self):
        name = " ".join(self.edit.text().split())
        if not name:
            msg = tr("Type a name.")
        elif self.taken(name):
            msg = self.taken_text or tr("There's a collection with that name already.")
        else:
            self.name = name
            self.accept()
            return
        self.error.setText(msg)
        self.error.show()
