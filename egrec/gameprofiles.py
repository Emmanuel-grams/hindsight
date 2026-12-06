"""Settings › Instant replay › Settings for each game: the games with a frame rate, quality or size of their own, used
while they run (Engine._profile_check). Each is a row with its three choices ("As set": the usual one) and a way to
take it off the list; games are added from the programs with a window open, or from a program file."""
from __future__ import annotations

import os

from PySide6.QtCore import QFileInfo
from PySide6.QtWidgets import QComboBox, QFileDialog, QFileIconProvider, QHBoxLayout, QLabel, QMenu, QVBoxLayout, QWidget

from . import audio, sources
from . import eg_theme as theme
from .capture_page import QUALITY, RESOLUTIONS
from .i18n import tr
from .widgets import Combo

FPS = [("", tr("Frame rate as set")), (0, tr("Native")), (30, tr("30 fps")), (60, tr("60 fps")), (120, tr("120 fps")), (144, tr("144 fps")),
       (165, tr("165 fps")), (240, tr("240 fps"))]
QUAL = [("", tr("Quality as set"))] + [(k, tr("{quality} quality", quality=t)) for k, t in QUALITY]
SIZES = [("", tr("Size as set"))] + list(RESOLUTIONS)


def _combo(items, width: int, name: str) -> QComboBox:
    c = Combo()
    for k, t in items:
        c.addItem(t, k)
    c.setFixedWidth(width)
    c.setAccessibleName(name)
    return c


def _icon(path: str):
    if path and os.path.exists(path):
        ic = QFileIconProvider().icon(QFileInfo(path))
        if not ic.isNull():
            return ic
    return theme.icon("game", "dim")


class GameList(QWidget):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.s = settings
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(48, 0, 16, 12)
        self.lay.setSpacing(6)
        self.refresh()

    def _games(self) -> list[dict]:
        return [dict(p) for p in self.s["game_profiles"] or [] if isinstance(p, dict) and p.get("exe")]

    def refresh(self):
        while self.lay.count():
            w = self.lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        games = self._games()
        if not games:
            self.hide()
            return
        self.show()
        for i, g in enumerate(games):
            self.lay.addWidget(self._row(i, g))

    def _row(self, i: int, g: dict) -> QWidget:
        row = QWidget()
        hl = QHBoxLayout(row)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(8)
        ic = QLabel()
        ic.setFixedSize(20, 20)
        ic.setPixmap(_icon(g.get("path", "")).pixmap(18, 18))
        hl.addWidget(ic)
        name = theme.label(g.get("name") or g["exe"], "Body")
        name.setToolTip(g["exe"])
        hl.addWidget(name, 1)
        for key, items, width, what in (("fps", FPS, 150, tr("Frame rate")), ("quality", QUAL, 170, tr("Quality")),
                                        ("resolution", SIZES, 120, tr("Size"))):
            c = _combo(items, width, tr("{what} for {name}", what=what, name=g.get('name') or g['exe']))
            v = g.get(key, "")
            c.setCurrentIndex(max(0, c.findData(v if v not in (None,) else "")))
            c.activated.connect(lambda n, c=c, key=key, i=i: self._set(i, key, c.itemData(n)))
            hl.addWidget(c)
        rm = theme.icon_button("delete", tr("Take {value} off the list", value=g.get('name') or g['exe']))
        rm.clicked.connect(lambda _=False, i=i: self._remove(i))
        hl.addWidget(rm)
        return row

    def _set(self, i: int, key: str, value):
        games = self._games()
        if 0 <= i < len(games):
            games[i][key] = value
            self.s.set("game_profiles", games)

    def _remove(self, i: int):
        games = self._games()
        if 0 <= i < len(games):
            games.pop(i)
            self.s.set("game_profiles", games)

    # ---------------------------------------------------------------- adding one
    def add_menu(self, anchor: QWidget):
        """The programs with a window open (not on the list yet), and a program file."""
        m = QMenu(anchor)
        have = {g["exe"].lower() for g in self._games()}
        seen = set()
        for w in sources.windows():
            exe = os.path.basename(w.exe or "")
            if not exe or exe.lower() in have or exe.lower() in seen or exe.lower() in audio.SHELL:
                continue
            seen.add(exe.lower())
            name = audio.app_name(exe, w.exe)
            a = m.addAction(w.icon or theme.icon("window"), f"{name}  ({exe})")
            a.triggered.connect(lambda _=False, exe=exe, name=name, path=w.exe: self._add(exe, name, path))
        if seen:
            m.addSeparator()
        a = m.addAction(theme.icon("folder"), tr("Choose a program file…"))
        a.triggered.connect(self._browse)
        m.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("Choose the game's program"), os.environ.get("ProgramFiles", ""),
                                              tr("Programs (*.exe)"))
        if path:
            exe = os.path.basename(path)
            self._add(exe, audio.app_name(exe, path), path)

    def _add(self, exe: str, name: str, path: str):
        games = self._games()
        if exe.lower() in {g["exe"].lower() for g in games}:
            return
        games.append({"exe": exe, "name": name or exe, "path": path or "", "fps": "", "quality": "", "resolution": ""})
        self.s.set("game_profiles", games)
