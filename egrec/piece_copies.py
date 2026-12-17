"""Copies of the editor's pieces that play another way (slowed, sped up, backwards, a still), made so for its player:
the player plays the timeline as an EDL of stretches of files, and a file can't be played slower or backwards in one,
so each such piece is made once, in the background, into a file of its own (the picture and every sound track, like
the clip) and kept in the cache. Until it's ready the piece plays as recorded, as long as it will be."""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from . import edits, exporter, paths
from .sequence import Part

KEEP_DAYS = 3            # copies not used for this long go


def folder() -> Path:
    return paths.cache_dir() / "pieces"


def _key(src: str, part: Part) -> str:
    try:
        st = os.stat(src)
        stamp = f"{st.st_size}:{int(st.st_mtime)}"
    except OSError:
        stamp = ""
    text = f"{os.path.normcase(os.path.abspath(src))}|{stamp}|{part[0]:.4f}|{part[1]:.4f}|{part.speed:g}|" \
           f"{int(part.back)}|{part.hold:.4f}"
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:20]


class PieceCopies(QObject):
    ready = Signal(str)                 # a copy of a piece of this file was made

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        self.ex = exporter.Exporter(settings)
        self.ex.finished.connect(self._done)
        self.queue: list[tuple[str, Part, dict]] = []
        self.busy: tuple[str, Part] | None = None
        self.failed: set[str] = set()
        self._pruned = False

    def path(self, src: str, part: Part) -> Path:
        return folder() / f"{_key(src, part)}.mkv"

    def get(self, src: str, part: Part, info: dict) -> str | None:
        """The copy of this piece, if it's made; else it's made (soon) and None. info: the clip's tracks, width,
        height, fps, hdr and duration."""
        p = self.path(src, part)
        if p.exists() and p.stat().st_size > 0:
            try:
                os.utime(p)             # used: kept
            except OSError:
                pass
            return str(p)
        k = p.name
        if k in self.failed or self.busy == (src, part) or any(q[0] == src and q[1] == part for q in self.queue):
            return None
        self.queue.append((src, part, dict(info)))
        self._next()
        return None

    def making(self) -> bool:
        return self.busy is not None or bool(self.queue)

    def only(self, src: str | None):
        """Copies for other files aren't wanted any more (another clip opened, or none)."""
        self.queue = [q for q in self.queue if q[0] == src]
        if self.busy is not None and self.busy[0] != src:
            self.ex.cancel()

    def stop(self):
        self.queue.clear()
        if self.busy is not None:
            self.ex.cancel()

    def _next(self):
        if self.busy is not None or not self.queue:
            return
        if not self._pruned:
            self._pruned = True
            self._prune()
        src, part, info = self.queue.pop(0)
        out = self.path(src, part)
        out.parent.mkdir(parents=True, exist_ok=True)
        dur = float(info.get("duration") or 0.0) or part[1]
        job = exporter.Job(src, 0.0, max(part[1], dur), "high", sound="all", tracks=list(info.get("tracks") or []),
                           width=int(info.get("width") or 0), height=int(info.get("height") or 0),
                           fps=float(info.get("fps") or 60.0), hdr=bool(info.get("hdr")),
                           edit=edits.Edit(keep=[part]), dest=str(out), draft=True)
        self.busy = (src, part)
        self.ex.start(job)

    def _done(self, ok: bool, _path: str, _msg: str):
        src, part = self.busy or ("", None)
        self.busy = None
        if part is not None:
            if ok:
                self.ready.emit(src)
            elif not self.ex.cancelled:
                self.failed.add(self.path(src, part).name)
        self._next()

    @staticmethod
    def _prune():
        """Copies not played for a few days go (they're made again when wanted)."""
        d = folder()
        if not d.is_dir():
            return
        old = time.time() - KEEP_DAYS * 86400
        for f in d.iterdir():
            try:
                if f.is_file() and f.stat().st_mtime < old:
                    f.unlink()
            except OSError:
                pass
