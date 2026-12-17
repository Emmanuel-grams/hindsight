"""The fonts words on the video can be in: Hindsight's own (EG Tessel), any font installed in Windows (for everyone or
for this user only: FFmpeg's libass finds them through DirectWrite, as Qt does), and font files added to Hindsight,
kept as copies in %LOCALAPPDATA%\\Hindsight\\fonts (libass is given that folder, with EG Tessel beside them)."""
from __future__ import annotations

import filecmp
import os
import shutil
import threading
from pathlib import Path

from . import paths

FONT = "EG Tessel"
FILES = (".ttf", ".otf", ".ttc")
_own: dict[str, list[str]] = {}         # a font file added (its copy) -> its families, once loaded in Qt
_lock = threading.Lock()


def own_dir() -> Path:
    return paths.cache_dir() / "fonts"


def clean(family: str) -> str:
    """A family's name as an ASS file or a style can hold it (these marks end or split them there)."""
    return "".join(c for c in str(family or "") if c not in "\\{},'\"\r\n").strip()


def load_own() -> list[str]:
    """The font files added before, made known to Qt (once): their families."""
    from PySide6.QtGui import QFontDatabase
    d = own_dir()
    if d.is_dir():
        for p in sorted(d.iterdir()):
            if p.suffix.lower() not in FILES or p.name.startswith("EGTessel-") or str(p) in _own:
                continue
            fid = QFontDatabase.addApplicationFont(str(p))
            with _lock:
                _own[str(p)] = list(QFontDatabase.applicationFontFamilies(fid)) if fid >= 0 else []
    with _lock:
        return sorted({f for v in _own.values() for f in v}, key=str.casefold)


def own_families() -> set[str]:
    with _lock:
        return {f for v in _own.values() for f in v}


def add_file(path: str) -> list[str]:
    """A font file added: copied into Hindsight's fonts (the same file again: the copy there) and made known to Qt.
    Its families; [] if it isn't a font Qt can open (then nothing is kept)."""
    from PySide6.QtGui import QFontDatabase
    src = Path(path)
    if src.suffix.lower() not in FILES or not src.is_file():
        return []
    d = own_dir()
    d.mkdir(parents=True, exist_ok=True)
    dest = d / src.name
    n = 2
    while dest.exists() and not filecmp.cmp(dest, src, shallow=False):
        dest = d / f"{src.stem} {n}{src.suffix}"
        n += 1
    fresh = not dest.exists()
    if fresh:
        shutil.copyfile(src, dest)
    if str(dest) in _own and _own[str(dest)]:
        return list(_own[str(dest)])
    fid = QFontDatabase.addApplicationFont(str(dest))
    fams = list(QFontDatabase.applicationFontFamilies(fid)) if fid >= 0 else []
    if not fams:
        if fid >= 0:
            QFontDatabase.removeApplicationFont(fid)
        if fresh:
            try:
                os.remove(dest)
            except OSError:
                pass
        return []
    with _lock:
        _own[str(dest)] = fams
    return fams


def families() -> list[str]:
    """Every font that can be chosen (but Hindsight's own), by name: installed and added ones."""
    from PySide6.QtGui import QFontDatabase
    out = set()
    for f in QFontDatabase.families():
        if f.startswith("@") or f == FONT or QFontDatabase.isPrivateFamily(f) or not clean(f):
            continue
        out.add(f)
    return sorted(out, key=str.casefold)


def readable(family: str) -> bool:
    """Its letters are letters (not a symbol font's pictures): its name can be shown in it."""
    from PySide6.QtGui import QFontDatabase
    return QFontDatabase.WritingSystem.Latin in QFontDatabase.writingSystems(family)


def saves_dir(used=()) -> str:
    """The folder libass is given for a save: Hindsight's fonts, and the ones added to it when one of them is used
    (EG Tessel copied beside them: libass takes one folder)."""
    if not set(used) & own_families():
        return str(paths.fonts_dir())
    d = own_dir()
    for p in paths.fonts_dir().glob("EGTessel-*.ttf"):
        q = d / p.name
        try:
            if not q.exists() or q.stat().st_size != p.stat().st_size:
                shutil.copyfile(p, q)
        except OSError:
            pass
    return str(d)
