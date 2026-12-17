"""The clip editor's timeline, laid out and worked like Premiere Pro's: a column of tools (Selection, Rolling edit,
Slip, Razor, Hand, Zoom), a time ruler with the In and Out marks and the playhead, the picture's lane (V1) with
pictures from the clip, and a lane for each sound track (A1, A2…) with its shape, each with its header on the left
(sound.py's TrackRow puts its controls there). Every lane shows the same pieces (sequence.py): what's done in one is
done in all. The timeline zooms (Ctrl or Alt and the wheel, = and -, \\ to fit) and scrolls (the wheel, the bar under
it, the Hand), and snaps to cuts, the playhead, In, Out and markers.

TimeView holds the state and does what the mouse asks; the widgets draw it."""
from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QIcon, QIconEngine, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QToolButton,
                               QVBoxLayout, QWidget)

from . import eg_theme as theme
from . import sequence as sq
from .editor_tools import hatch
from .i18n import tr, trn

HEADER_W = 224                  # the track headers' column
RULER_H, VIDEO_H, AUDIO_H, ZOOM_H = 28, 54, 44, 14
EDGE_PX = 7                     # how near an end the pointer trims it
SNAP_PX = 9                     # how near something a drag snaps to it
MAX_PPS = 2400.0                # zoomed in as far as it goes: pixels a second

TOOLS = [
    ("select", tr("Selection"), "key_tool_select", "pointer",
     tr("Click a piece to select it (Ctrl or Shift for more), drag it to move it (Alt: a copy), drag an end to trim it. "
     "The rest moves up: no gaps.")),
    ("roll", tr("Rolling edit"), "key_tool_roll", "roll",
     tr("Drag a cut between two pieces: one gets longer, the other shorter, the whole stays as long.")),
    ("slip", tr("Slip"), "key_tool_slip", "trim",
     tr("Drag a piece to show an earlier or later stretch of the recording, as long, in the same place.")),
    ("razor", tr("Razor"), "key_tool_razor", "cut", tr("Click a piece to cut it there.")),
    ("hand", tr("Hand"), "key_tool_hand", "touch", tr("Drag to scroll the timeline.")),
    ("zoom", tr("Zoom"), "key_tool_zoom", "zoom", tr("Click to zoom in, Alt+click to zoom out.")),
]
TOOL_NAME = {k: n for k, n, *_ in TOOLS}


def clock(t: float, frames: float = 0.0) -> str:
    """0:12, 1:02:05; with frames (the frame rate): 0:12:30."""
    t = max(0.0, t)
    if frames:
        n = int(round(t * frames))
        per = int(round(frames))
        s, f = divmod(n, per)
        return f"{s // 60}:{s % 60:02d}:{f:02d}"
    s = int(round(t))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def short(t: float) -> str:
    """0:06.5"""
    t = max(0.0, t)
    m, s = divmod(t, 60)
    return f"{int(m)}:{s:04.1f}"


# ---------------------------------------------------------------- icons the font hasn't got, on a 16 px grid

theme.GLYPHS.update({"pointer": 0xE8B0, "touch": 0xE7C9, "zoom": 0xE71E})


def _draw(name: str, p: QPainter, r: QRectF, c: QColor):
    s = min(r.width(), r.height()) / 16.0
    p.save()
    p.translate(r.center().x() - 8 * s, r.center().y() - 8 * s)
    p.scale(s, s)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(c, 1.3)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath()

    def arrow(x0, x1, y):
        path.moveTo(x0, y)
        path.lineTo(x1, y)
        d = 2.6 if x1 > x0 else -2.6
        path.moveTo(x1 - d, y - 2.6)
        path.lineTo(x1, y)
        path.lineTo(x1 - d, y + 2.6)

    if name == "mark_in":
        path.moveTo(10.5, 2.5)
        path.lineTo(5.5, 2.5)
        path.lineTo(5.5, 13.5)
        path.lineTo(10.5, 13.5)
    elif name == "mark_out":
        path.moveTo(5.5, 2.5)
        path.lineTo(10.5, 2.5)
        path.lineTo(10.5, 13.5)
        path.lineTo(5.5, 13.5)
    elif name == "go_in":
        path.moveTo(5.5, 3.5)
        path.lineTo(2.5, 3.5)
        path.lineTo(2.5, 12.5)
        path.lineTo(5.5, 12.5)
        arrow(14, 5.5, 8)
    elif name == "go_out":
        path.moveTo(10.5, 3.5)
        path.lineTo(13.5, 3.5)
        path.lineTo(13.5, 12.5)
        path.lineTo(10.5, 12.5)
        arrow(2, 10.5, 8)
    elif name == "extract":                     # the part between the marks lifted out, the rest closing up
        path.addRoundedRect(QRectF(1.5, 9.5, 4, 4), 1, 1)
        path.addRoundedRect(QRectF(10.5, 9.5, 4, 4), 1, 1)
        path.moveTo(8, 11)
        path.lineTo(8, 2.5)
        path.moveTo(5.4, 5)
        path.lineTo(8, 2.5)
        path.lineTo(10.6, 5)
    elif name == "magnet":
        path.moveTo(3.5, 2.5)
        path.lineTo(3.5, 8)
        path.arcTo(QRectF(3.5, 3.5, 9, 9), 180, 180)
        path.lineTo(12.5, 2.5)
        path.moveTo(2.5, 5.5)
        path.lineTo(5.5, 5.5)
        path.moveTo(10.5, 5.5)
        path.lineTo(13.5, 5.5)
    elif name == "roll":
        path.moveTo(8, 2.5)
        path.lineTo(8, 13.5)
        arrow(6, 1.5, 8)
        arrow(10, 14.5, 8)
    p.drawPath(path)
    p.restore()


class _PathIcon(QIconEngine):
    def __init__(self, name: str):
        super().__init__()
        self._name = name

    def paint(self, painter, rect, mode, state):
        k = theme.tokens()
        if mode == QIcon.Mode.Disabled:
            c = theme.alpha(k.text3, .55)
        elif state == QIcon.State.On:
            c = k.accentText
        elif mode in (QIcon.Mode.Active, QIcon.Mode.Selected):
            c = k.text
        else:
            c = theme.blend(k.text, k.text2, .45)
        _draw(self._name, painter, QRectF(rect), c)

    def pixmap(self, size, mode, state):
        pm = QPixmap(size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        self.paint(p, QRect(0, 0, size.width(), size.height()), mode, state)
        p.end()
        return pm

    def clone(self):
        return _PathIcon(self._name)


DRAWN = {"mark_in", "mark_out", "go_in", "go_out", "extract", "magnet", "roll"}


def icon(name: str) -> QIcon:
    return QIcon(_PathIcon(name)) if name in DRAWN else theme.icon(name)


def tool_button(name: str, tip: str, checkable: bool = False, size: int = 16) -> QToolButton:
    b = theme.icon_button("more", tip, size, checkable)
    b.setIcon(icon(name))
    return b


def _cursor(name: str, hot=(3, 3)) -> QCursor:
    pm = QPixmap(24, 24)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    for dx, dy, col in ((1, 1, QColor(0, 0, 0, 170)), (0, 0, QColor(255, 255, 255))):
        theme.paint_glyph(p, QRectF(dx, dy, 22, 22), chr(theme.GLYPHS[name]), col, 18)
    p.end()
    return QCursor(pm, *hot)


# ---------------------------------------------------------------- the state, and what the mouse does

class TimeView(QObject):
    changed = Signal()                  # the pieces, the selection or the view changed: draw everything again
    overlay = Signal()                  # only what's drawn over it (the pointer's guide, the playhead)
    edited = Signal(str)                # the timeline was changed (and can be undone): what was done
    seek = Signal(float)                # the playhead moved by hand (timeline time)
    toolChanged = Signal(str)
    message = Signal(str, str)          # (text, role) for the editor's toast
    contextWanted = Signal(object, int, float, object)     # lane, piece, timeline time, where on screen
    musicMoved = Signal(float)          # the music's lane dragged: where it starts in the saved file
    soundMoved = Signal(int, float)     # a sound effect dragged: which, where it starts in the saved file
    soundMenu = Signal(int, object)     # a sound effect right-clicked: which, where on screen

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        self.seq = sq.Sequence()
        self.history = sq.History()
        self.extra_get = lambda: None   # what else Undo keeps (the editor's tracks' changes, the look)
        self.extra_set = lambda v, what="": None    # what: the change being undone or redone ("" for none)
        self.pps = 10.0                 # pixels a second
        self.left = 0.0                 # the time at the lanes' left edge
        self.width = 600
        self.fitted = True              # the whole timeline in sight (kept so as it changes)
        self.pos = 0.0                  # the playhead, timeline time
        self.sel: set[int] = set()      # pieces selected (uids)
        self.tool = "select"
        self.fps = 60.0
        self.markers: list[float] = []  # in the recording's time
        self.picture = True
        self.strip: QPixmap | None = None
        self.strip_cols, self.strip_n, self.strip_each = 0, 0, 1.0
        self.music_start = 0.0          # the music, in the saved file's time (None: no music)
        self.guide: tuple[float, str] | None = None     # a line drawn across every lane: (time, kind)
        self.hover: tuple[str, int] | None = None       # the end under the pointer: ("in"/"out", piece)
        self.drag: dict | None = None
        self.version = 0

    # ---------------------------------------------------------------- settings
    @property
    def snapping(self) -> bool:
        return bool(self.s["editor_snap"])

    def set_snapping(self, on: bool):
        self.s.set("editor_snap", bool(on))
        self.message.emit(tr("Snapping on: drags stop at cuts, the playhead, In, Out and markers.") if on else
                          tr("Snapping off."), "dim")

    def set_tool(self, tool: str):
        if tool in TOOL_NAME and tool != self.tool:
            self.tool = tool
            self.guide = self.hover = None
            self.toolChanged.emit(tool)
            self.overlay.emit()

    # ---------------------------------------------------------------- the clip
    def reset(self, duration: float, fps: float, picture: bool, markers: list[float]):
        self.seq.reset(duration)
        self.seq.set_fps(fps or 60.0)
        self.history.clear()
        self.sel.clear()
        self.pos = 0.0
        self.fps = fps or 60.0
        self.picture = picture
        self.markers = sorted(float(m) for m in markers or [])
        self.strip = None
        self.strip_n = 0
        self.drag = self.guide = self.hover = None
        self.fit()

    def bump(self):
        self.version += 1
        self.changed.emit()

    # ---------------------------------------------------------------- where on screen
    def x(self, t: float) -> float:
        return (t - self.left) * self.pps

    def t(self, x: float) -> float:
        return self.left + x / self.pps

    @property
    def visible(self) -> float:
        return self.width / self.pps

    def fit_pps(self) -> float:
        return max(0.05, (self.width - 14) / max(0.5, self.seq.length))

    def set_width(self, w: int):
        if w != self.width and w > 10:
            self.width = w
            if self.fitted:
                self.fit()
            else:
                self.pps = max(self.pps, self.fit_pps())
                self._clamp()
                self.bump()

    def fit(self):
        self.pps = self.fit_pps()
        self.left = 0.0
        self.fitted = True
        self.bump()

    def zoom_by(self, f: float, x: float | None = None):
        if x is None:
            px = self.x(self.pos)
            x = px if 0 <= px <= self.width else self.width / 2
        t = self.t(x)
        lo = self.fit_pps()
        self.pps = max(lo, min(MAX_PPS, self.pps * f))
        self.left = t - x / self.pps
        self.fitted = self.pps <= lo * 1.001
        if self.fitted:
            self.left = 0.0
        self._clamp()
        self.bump()

    def scroll_to(self, left: float):
        self.left = left
        self._clamp()
        self.bump()

    def _clamp(self):
        most = max(0.0, self.seq.length - self.visible + 12 / self.pps)
        self.left = max(0.0, min(self.left, most))

    def follow(self, t: float):
        """As it plays: a page on when the playhead leaves the right edge."""
        x = self.x(t)
        if not self.fitted and (x > self.width - 8 or x < 0):
            self.scroll_to(t - 0.06 * self.visible)

    def set_pos(self, t: float):
        if abs(t - self.pos) > 1e-6:
            self.pos = t
            self.overlay.emit()

    # ---------------------------------------------------------------- snapping
    def targets(self, skip_pos: bool = False, upto: float | None = None) -> list[float]:
        """What drags snap to (upto: only what's before it, when everything after it moves)."""
        seq = self.seq
        out = list(seq.edit_points())
        if not skip_pos:
            out.append(self.pos)
        if seq.has_range():
            out += [seq.inn, seq.out_t]
        for m in self.markers:
            for i in seq.holding(m):
                out.append(seq.seq_of(i, m))
        return [t for t in out if upto is None or t <= upto + 1e-6]

    def snapped(self, t: float, targets: list[float], force: bool = False) -> tuple[float, bool]:
        if not (self.snapping or force):
            return t, False
        got = sq.snap(t, targets, SNAP_PX / self.pps)
        return (got, True) if got is not None else (t, False)

    # ---------------------------------------------------------------- changes, with Undo
    def state(self) -> tuple:
        return self.seq.state(), self.extra_get()

    def restore(self, st: tuple, what: str = ""):
        seq_state, extra = st
        self.seq.restore(seq_state)
        self.extra_set(extra, what)

    def commit(self, before: tuple, what: str):
        """After a change: kept for Undo when something really changed."""
        if before == self.state():
            return False
        self.history.push(before, what)
        self.sel = {u for u in self.sel if self.seq.by_uid(u) >= 0}
        if self.fitted:
            self.pps = self.fit_pps()
            self.left = 0.0
        self._clamp()
        self.bump()
        self.edited.emit(what)
        return True

    def do(self, what: str, fn):
        """A change from a key or a button."""
        before = self.state()
        out = fn()
        self.commit(before, what)
        return out

    def undo(self):
        st = self.history.undo(self.state())
        if st is None:
            self.message.emit(tr("Nothing to undo."), "dim")
            return
        what = self.history.redo_name()
        self.restore(st, what)
        self._after_history(tr("Undone: {lower}.", lower=what.lower()))

    def redo(self):
        st = self.history.redo(self.state())
        if st is None:
            self.message.emit(tr("Nothing to redo."), "dim")
            return
        what = self.history.undo_name()
        self.restore(st, what)
        self._after_history(tr("Redone: {lower}.", lower=what.lower()))

    def _after_history(self, text: str):
        self.sel = {u for u in self.sel if self.seq.by_uid(u) >= 0}
        if self.fitted:
            self.pps = self.fit_pps()
            self.left = 0.0
        self._clamp()
        self.pos = min(self.pos, self.seq.length)
        self.bump()
        self.edited.emit("")
        self.message.emit(text, "dim")

    # ---------------------------------------------------------------- what keys and buttons do
    def selected(self) -> list[int]:
        """The pieces selected, in the timeline's order (indices)."""
        return [i for i, p in enumerate(self.seq.pieces) if p.uid in self.sel]

    def select(self, uids, add: bool = False):
        self.sel = (self.sel | set(uids)) if add else set(uids)
        self.bump()

    def select_at_playhead(self):
        i = self.seq.index_at(self.pos)
        if i >= 0:
            self.select([self.seq.pieces[i].uid])

    def select_all(self):
        self.select([p.uid for p in self.seq.pieces])

    def cut_here(self, t: float | None = None) -> bool:
        t = self.pos if t is None else t
        if not self.seq.pieces:
            return False
        ok = self.do(tr("Cut"), lambda: self.seq.cut(t))
        if not ok:
            self.message.emit(tr("Move the playhead away from the cuts and the ends to cut here."), "warn")
        return ok

    def delete_selected(self) -> bool:
        if not self.sel:
            self.message.emit(tr("Select a piece first: click it, or press D for the one at the playhead."), "warn")
            return False
        n = len(self.sel)
        why = self.do(tr("Delete") if n == 1 else tr("Delete {n} pieces", n=n), lambda: self.seq.delete(self.sel))
        if why:
            self.message.emit(why, "warn")
            return False
        self.sel.clear()
        self.pos = min(self.pos, self.seq.length)
        self.bump()
        return True

    def leave_out(self) -> bool:
        """Leaves the selected pieces out, or keeps them again (the one at the playhead when none is selected)."""
        idx = self.selected() or ([self.seq.index_at(self.pos)] if self.seq.pieces else [])
        if not idx:
            return False
        pieces = [self.seq.pieces[i] for i in idx]
        on = not all(p.on for p in pieces)
        why = self.do(tr("Keep") if on else tr("Leave out"), lambda: self.seq.set_on([p.uid for p in pieces], on))
        if why and why != "nothing":
            self.message.emit(why, "warn")
            return False
        return True

    def trim_to_playhead(self, start: bool) -> bool:
        """Q: the piece at the playhead loses what's before the playhead; W: what's after it (the rest moves up)."""
        seq = self.seq
        i, _src = seq.src_at(self.pos)
        if i < 0:
            return False
        s, e = seq.span(i)
        if start:
            if self.pos - s < seq.min:
                self.message.emit(tr("The playhead is at the piece's start: nothing before it to trim."), "warn")
                return False
            ok = self.do(tr("Trim the start"), lambda: seq.trim_start_len(i, e - self.pos))
            if ok:
                self.pos = s
                self.seek.emit(s)
            return ok
        if e - self.pos < seq.min:
            self.message.emit(tr("The playhead is at the piece's end: nothing after it to trim."), "warn")
            return False
        return self.do(tr("Trim the end"), lambda: seq.trim_end_len(i, self.pos - s))

    def extract(self) -> bool:
        seq = self.seq
        if not seq.has_range():
            self.message.emit(tr("Mark In and Out first (I and O): Extract takes out what's between them."), "warn")
            return False
        lo = seq.inn
        why = self.do(tr("Extract"), lambda: seq.delete_range(seq.inn, seq.out_t))
        if why:
            self.message.emit(why, "warn")
            return False
        self.sel.clear()
        self.pos = lo
        self.seek.emit(lo)
        return True

    def mark_in(self, t: float | None = None):
        self.do(tr("Mark In"), lambda: self.seq.set_in(self.pos if t is None else t))

    def mark_out(self, t: float | None = None):
        self.do(tr("Mark Out"), lambda: self.seq.set_out(self.pos if t is None else t))

    def clear_marks(self):
        if self.seq.has_range():
            self.do(tr("Clear In and Out"), self.seq.clear_range)

    def mark_piece(self):
        """X: In and Out around the piece at the playhead (or the ones selected)."""
        idx = self.selected() or ([self.seq.index_at(self.pos)] if self.seq.pieces else [])
        if not idx:
            return

        def go():
            s = self.seq.span(min(idx))[0]
            e = self.seq.span(max(idx))[1]
            self.seq.clear_range()
            self.seq.set_out(e)
            self.seq.set_in(s)
        self.do(tr("Mark the piece"), go)

    def start_over(self):
        self.do(tr("Start over"), lambda: self.seq.reset(self.seq.duration))
        self.sel.clear()
        self.fit()

    def edit_near(self, forward: bool) -> float | None:
        """The next or previous cut, In, Out or end (Up and Down)."""
        pts = sorted(set(self.seq.edit_points()))
        if forward:
            later = [t for t in pts if t > self.pos + 1e-3]
            return later[0] if later else None
        earlier = [t for t in pts if t < self.pos - 1e-3]
        return earlier[-1] if earlier else None

    def marker_near(self, forward: bool) -> float | None:
        pts = sorted(t for t in self.targets(skip_pos=True) if any(
            abs(t - self.seq.seq_of(i, m)) < 1e-6 for m in self.markers for i in self.seq.holding(m)))
        if forward:
            later = [t for t in pts if t > self.pos + 1e-3]
            return later[0] if later else None
        earlier = [t for t in pts if t < self.pos - 1e-3]
        return earlier[-1] if earlier else None

    # ---------------------------------------------------------------- the mouse on a lane
    def hit(self, x: float) -> tuple[str, int]:
        """What's under the pointer: ("edge", k) at the k-th edit point (0 the start … n the end), ("piece", i), or
        ("empty", -1) past the end."""
        pts = self.seq.edit_points()
        best, gap = -1, EDGE_PX + 0.01
        for k, e in enumerate(pts):
            d = abs(self.x(e) - x)
            if d < gap:
                best, gap = k, d
        if best >= 0:
            return "edge", best
        t = self.t(x)
        if 0 <= t < self.seq.length:
            return "piece", self.seq.index_at(t)
        return "empty", -1

    def _trim_side(self, k: int, x: float) -> tuple[str, int] | None:
        """At the k-th edit point, which end the pointer takes: ("out", piece) left of it, ("in", piece) right."""
        n = len(self.seq.pieces)
        if not n:
            return None
        left_side = x < self.x(self.seq.edit_points()[k])
        if k == 0:
            return "in", 0
        if k == n:
            return "out", n - 1
        return ("out", k - 1) if left_side else ("in", k)

    def cursor_for(self, x: float, lane) -> QCursor | Qt.CursorShape:
        kind, k = self.hit(x)
        tool = self.tool
        if tool == "select":
            if kind == "edge":
                return Qt.CursorShape.SizeHorCursor
            return Qt.CursorShape.ArrowCursor
        if tool == "roll":
            return Qt.CursorShape.SplitHCursor if kind == "edge" and 0 < k < len(self.seq.pieces) else \
                Qt.CursorShape.ArrowCursor
        if tool == "slip":
            return Qt.CursorShape.SizeHorCursor if kind == "piece" else Qt.CursorShape.ArrowCursor
        if tool == "razor":
            return _cursor("cut", (11, 11))
        if tool == "hand":
            return Qt.CursorShape.ClosedHandCursor if self.drag else Qt.CursorShape.OpenHandCursor
        return _cursor("zoom", (9, 9))

    def hover_at(self, x: float | None):
        """The pointer over a lane (None: it left): the end it would trim, the razor's line."""
        guide, hover = None, None
        if x is not None and self.drag is None:
            kind, k = self.hit(x)
            if self.tool == "razor":
                t = self.t(x)
                if 0 < t < self.seq.length:
                    t, _ = self.snapped(t, self.targets())
                    guide = (t, "razor")
            elif self.tool == "select" and kind == "edge":
                hover = self._trim_side(k, x)
            elif self.tool == "roll" and kind == "edge" and 0 < k < len(self.seq.pieces):
                hover = ("roll", k - 1)
        if (guide, hover) != (self.guide, self.hover):
            self.guide, self.hover = guide, hover
            self.overlay.emit()

    def press(self, x: float, mods, button, where=None, lane=None):
        seq = self.seq
        if not seq.pieces:
            return
        t = self.t(x)
        kind, k = self.hit(x)
        if button == Qt.MouseButton.RightButton:
            if kind in ("piece", "edge"):
                i = seq.index_at(t) if kind == "piece" else max(0, min(len(seq.pieces) - 1, seq.index_at(t)))
                if seq.pieces[i].uid not in self.sel:
                    self.select([seq.pieces[i].uid])
                self.contextWanted.emit(lane, i, max(0.0, min(t, seq.length)), where)
            return
        if button != Qt.MouseButton.LeftButton:
            return
        before = self.state()
        tool = self.tool
        if tool == "hand":
            self.drag = {"op": "hand", "x0": x, "left0": self.left}
        elif tool == "zoom":
            self.zoom_by(0.5 if mods & Qt.KeyboardModifier.AltModifier else 2.0, x)
        elif tool == "razor":
            if 0 < t < seq.length:
                t, _ = self.snapped(t, self.targets())
                self.cut_here(t)
        elif tool == "roll":
            if kind == "edge" and 0 < k < len(seq.pieces):
                cut = seq.edit_points()[k]
                self.drag = {"op": "roll", "i": k - 1, "before": before, "st": seq.state(), "off": cut - t,
                             "cut": cut, "targets": [p for p in self.targets() if abs(p - cut) > 1e-6]}
            else:
                self._click_seek(t)
        elif tool == "slip":
            if kind == "piece":
                self.select([seq.pieces[k].uid])
                self.drag = {"op": "slip", "i": k, "before": before, "st": seq.state(), "t0": t}
            else:
                self._click_seek(t)
        else:                                               # Selection
            if kind == "edge":
                side, i = self._trim_side(k, x)
                s, e = seq.span(i)
                edge = e if side == "out" else s
                self.drag = {"op": "trim_" + side, "i": i, "before": before, "st": seq.state(), "off": edge - t,
                             "t0": t, "s": s, "targets": self.targets(upto=s if side == "in" else s)}
                self.select([seq.pieces[i].uid])
            elif kind == "piece":
                uid = seq.pieces[k].uid
                add = bool(mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier))
                if add:
                    self.sel ^= {uid}
                    self.bump()
                elif uid not in self.sel:
                    self.select([uid])
                self.drag = {"op": "press", "x0": x, "t0": t, "uid": uid, "add": add, "before": before}
            else:
                if self.sel:
                    self.select([])
                self._click_seek(t)

    def _click_seek(self, t: float):
        t = max(0.0, min(t, self.seq.length))
        self.pos = t
        self.seek.emit(t)
        self.overlay.emit()

    def move_to(self, x: float, mods):
        d = self.drag
        if not d:
            return
        seq = self.seq
        t = self.t(x)
        op = d["op"]
        if op == "hand":
            self.scroll_to(d["left0"] - (x - d["x0"]) / self.pps)
            return
        if op == "press":
            if abs(x - d["x0"]) < 5:
                return
            d["op"] = op = "move"
            d["uids"] = [p.uid for p in seq.pieces if p.uid in self.sel]
        if op == "move":
            pts = seq.edit_points()
            b = min(range(len(pts)), key=lambda j: abs(pts[j] - t))
            d["to_full"] = b
            d["to_rest"] = sum(1 for p in seq.pieces[:b] if p.uid not in self.sel)
            d["copy"] = bool(mods & Qt.KeyboardModifier.AltModifier)
            self.guide = (pts[b], "insert")
            self.overlay.emit()
            return
        seq.restore(d["st"])
        snapped = False
        if op == "trim_out":
            i = d["i"]
            edge, snapped = self.snapped(t + d["off"], d["targets"])
            seq.trim_end_len(i, edge - d["s"])        # (as long as it plays: a slowed piece takes less of the recording)
            self.guide = (seq.span(i)[1], "snap" if snapped else "edge")
        elif op == "trim_in":
            i = d["i"]
            moved, snapped = self.snapped(d["s"] + (t - d["t0"]), d["targets"])
            seq.trim_start_len(i, seq.pieces[i].length - (moved - d["s"]))
            self.guide = (d["s"], "snap" if snapped else "edge")
        elif op == "roll":
            cut, snapped = self.snapped(t + d["off"], d["targets"])
            seq.roll(d["i"], cut - d["cut"])
            self.guide = (seq.span(d["i"])[1], "snap" if snapped else "edge")
        elif op == "slip":
            seq.slip(d["i"], -(t - d["t0"]))
            self.guide = None
        self.bump()

    def release(self, x: float, mods):
        d, self.drag = self.drag, None
        self.guide = None
        if not d:
            return
        seq = self.seq
        op = d["op"]
        if op == "hand":
            return
        if op == "press":                                   # a click: select, and the playhead there
            if not d["add"] and len(self.sel) > 1:
                self.select([d["uid"]])
            self._click_seek(d["t0"])
            return
        if op == "move":
            uids = d.get("uids") or []
            if d.get("copy"):
                def dup():
                    new = seq.duplicate(uids, d["to_full"])
                    self.sel = set(new)
                self.do(tr("Copy") if len(uids) == 1 else tr("Copy {count} pieces", count=len(uids)), dup)
            else:
                self.do(tr("Move") if len(uids) == 1 else tr("Move {count} pieces", count=len(uids)),
                        lambda: seq.move(uids, d["to_rest"]))
            self.overlay.emit()
            return
        what = {"trim_in": "Trim", "trim_out": "Trim", "roll": "Rolling edit", "slip": "Slip"}[op]
        if self.commit(d["before"], what):
            i = d["i"]
            if op in ("trim_out", "roll"):
                self.pos = seq.span(i)[1] - 0.5 / self.fps
            else:
                self.pos = seq.span(i)[0]
            self.seek.emit(max(0.0, self.pos))
        else:
            self.overlay.emit()

    def wheel(self, x: float, dy: int, dx: int, mods) -> bool:
        """Ctrl or Alt and the wheel zoom; the wheel scrolls along when zoomed in. Whether it was used."""
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier):
            steps = (dy or dx) / 120.0
            if steps:
                self.zoom_by(1.25 ** steps, x)
            return True
        if mods & Qt.KeyboardModifier.ShiftModifier and not dx:
            dx, dy = dy, 0
        if self.fitted:
            return False
        amount = (dx or dy) / 120.0
        if not amount:
            return False
        self.scroll_to(self.left - amount * 80 / self.pps)
        return True


# ---------------------------------------------------------------- the lanes

class Lane(QWidget):
    """A lane of the timeline: the pieces, each in a box, what's inside drawn by the kind of lane. Drawn into a picture
    when something changes; the playhead and the pointer's guide over it."""

    def __init__(self, tv: TimeView, height: int):
        super().__init__()
        self.tv = tv
        self.setFixedHeight(height)
        self.setMinimumWidth(60)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._cache: QPixmap | None = None
        tv.changed.connect(self._dirty)
        tv.overlay.connect(self.update)
        theme.notifier.changed.connect(self._dirty)

    def _dirty(self):
        self._cache = None
        self.update()

    def resizeEvent(self, e):
        self._cache = None
        super().resizeEvent(e)

    # what the kind of lane draws
    def content(self, p: QPainter, r: QRectF, i: int, s: float):
        pass

    def body_fill(self, k) -> QColor:
        return k.raised

    def pieces_shown(self) -> bool:
        return True

    def _render(self) -> QPixmap:
        k = theme.tokens()
        tv = self.tv
        seq = tv.seq
        dpr = self.devicePixelRatioF()
        pm = QPixmap(int(self.width() * dpr), int(self.height() * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(k.panel)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        h = self.height()
        p.setPen(QPen(k.line, 1))
        p.drawLine(QPointF(0, h - 0.5), QPointF(self.width(), h - 0.5))
        shade = QColor(0, 0, 0, 120) if k.dark else QColor(255, 255, 255, 150)
        if self.pieces_shown():
            s = 0.0
            for i, piece in enumerate(seq.pieces):
                e = s + piece.length
                x0, x1 = tv.x(s), tv.x(e)
                if x1 >= 0 and x0 <= self.width():
                    r = QRectF(x0 + 0.5, 3.5, max(1.0, x1 - x0 - 1.0), h - 7)
                    path = QPainterPath()
                    path.addRoundedRect(r, 4, 4)
                    p.save()
                    p.setClipPath(path)
                    p.fillRect(r, self.body_fill(k))
                    self.content(p, r, i, s)
                    if not piece.on:
                        p.fillRect(r, shade)
                        hatch(p, r, theme.alpha(k.text2, .35), 8)
                    if piece.uid in tv.sel:
                        p.fillRect(r, theme.alpha(k.accent, .14))
                    p.restore()
                    sel = piece.uid in tv.sel
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(k.accent if sel else theme.alpha(k.text3, .7), 2 if sel else 1))
                    p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5) if sel else r, 4, 4)
                    if not piece.on and r.width() > 70 and h >= 40:
                        self._chip(p, r, tr("Left out"))
                s = e
        else:
            self.content(p, QRectF(0, 3.5, self.width(), h - 7), -1, 0.0)
        if seq.has_range():                                 # outside In…Out: not saved
            xa, xb = tv.x(seq.inn), tv.x(seq.out_t)
            dim = QColor(0, 0, 0, 90) if k.dark else QColor(255, 255, 255, 120)
            if xa > 0:
                p.fillRect(QRectF(0, 0, xa, h - 1), dim)
            if xb < self.width():
                p.fillRect(QRectF(xb, 0, self.width() - xb, h - 1), dim)
        p.end()
        return pm

    def _chip(self, p: QPainter, r: QRectF, text: str):
        k = theme.tokens()
        f = theme.font("Caption")
        p.setFont(f)
        w = p.fontMetrics().horizontalAdvance(text) + 14
        lab = QRectF(r.center().x() - w / 2, r.center().y() - 9, w, 18)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.alpha(k.raised, .92))
        p.drawRoundedRect(lab, 5, 5)
        p.setPen(QPen(k.text2, 1))
        p.drawText(lab, int(Qt.AlignmentFlag.AlignCenter), text)

    def paintEvent(self, e):
        if self._cache is None or self._cache.deviceIndependentSize().toSize() != self.size():
            self._cache = self._render()
        p = QPainter(self)
        p.drawPixmap(0, 0, self._cache)
        k = theme.tokens()
        tv = self.tv
        h = self.height()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if tv.hover and self.pieces_shown() and tv.seq.pieces:      # the end the pointer would trim
            side, i = tv.hover
            s, e2 = tv.seq.span(i)
            pen = QPen(k.accent, 2.5)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            p.setPen(pen)
            if side == "roll":
                x = tv.x(e2)
                p.drawLine(QPointF(x, 3), QPointF(x, h - 4))
            else:
                x = tv.x(e2) - 2 if side == "out" else tv.x(s) + 2
                d = -6 if side == "out" else 6
                p.drawPolyline([QPointF(x + d, 4.5), QPointF(x, 4.5), QPointF(x, h - 5.5), QPointF(x + d, h - 5.5)])
        if tv.guide is not None:
            t, kind = tv.guide
            x = tv.x(t)
            col = {"razor": k.text, "insert": k.accent, "snap": k.accent}.get(kind, theme.alpha(k.text, .7))
            p.setPen(QPen(col, 3 if kind == "insert" else 1.5, Qt.PenStyle.DashLine if kind == "razor"
                          else Qt.PenStyle.SolidLine))
            p.drawLine(QPointF(x, 0), QPointF(x, h))
        x = tv.x(tv.pos)
        if -2 <= x <= self.width() + 2:
            p.setPen(QPen(k.text, 1.5))
            p.drawLine(QPointF(x, 0), QPointF(x, h))

    # the mouse: all lanes do the same
    def mousePressEvent(self, e):
        self.tv.press(e.position().x(), e.modifiers(), e.button(), e.globalPosition().toPoint(), self)
        self.setCursor(self.tv.cursor_for(e.position().x(), self))

    def mouseMoveEvent(self, e):
        x = e.position().x()
        if self.tv.drag:
            self.tv.move_to(x, e.modifiers())
        else:
            self.tv.hover_at(x)
            self.setCursor(self.tv.cursor_for(x, self))

    def mouseReleaseEvent(self, e):
        self.tv.release(e.position().x(), e.modifiers())
        self.setCursor(self.tv.cursor_for(e.position().x(), self))

    def leaveEvent(self, e):
        if not self.tv.drag:
            self.tv.hover_at(None)

    def wheelEvent(self, e):
        a = e.angleDelta()
        if not self.tv.wheel(e.position().x(), a.y(), a.x(), e.modifiers()):
            e.ignore()


class VideoLane(Lane):
    """V1: pictures from the clip, each piece its own stretch of it, and where it comes from."""

    def __init__(self, tv: TimeView):
        super().__init__(tv, VIDEO_H)
        self.setToolTip("")

    def content(self, p, r, i, s):
        tv = self.tv
        piece = tv.seq.pieces[i]
        strip = tv.strip
        if strip is not None and tv.strip_n:
            tile_w = strip.width() / max(1, tv.strip_cols)
            want = r.height() * tile_w / max(1, strip.height())
            x = r.left()
            while x < r.right():
                if x + want >= 0 and x <= self.width():
                    src = piece.src(tv.t(x + want / 2) - s)
                    j = max(0, min(tv.strip_n - 1, int(src / tv.strip_each)))
                    p.drawPixmap(QRectF(x, r.top(), want, r.height()), strip,
                                 QRectF(j * tile_w, 0, tile_w, strip.height()))
                x += want
        if r.width() > 64:                                  # where in the recording it comes from
            f = theme.font("Caption")
            f.setPixelSize(10)
            p.setFont(f)
            text = short(piece.a)
            w = p.fontMetrics().horizontalAdvance(text) + 10
            lab = QRectF(max(r.left(), 0) + 4, r.top() + 4, w, 15)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawRoundedRect(lab, 4, 4)
            p.setPen(QPen(QColor(235, 235, 240), 1))
            p.drawText(lab, int(Qt.AlignmentFlag.AlignCenter), text)
            how = piece_how(piece)
            if how:                                         # how it plays, when not as recorded
                w2 = p.fontMetrics().horizontalAdvance(how) + 10
                if lab.right() + 6 + w2 <= r.right() - 4:
                    lab2 = QRectF(lab.right() + 4, lab.top(), w2, 15)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(255, 122, 61, 210))
                    p.drawRoundedRect(lab2, 4, 4)
                    p.setPen(QPen(QColor(23, 18, 15), 1))
                    p.drawText(lab2, int(Qt.AlignmentFlag.AlignCenter), how)


def piece_how(piece) -> str:
    """How a piece plays, said short ("" as recorded): "0.5×", "Backwards", "Still"…"""
    if piece.hold:
        return tr("Still")
    bits = [tr("Backwards")] if piece.back else []
    if piece.speed != 1:
        bits.append(f"{piece.speed:g}×")
    return " · ".join(bits)


class AudioLane(Lane):
    """A sound track's lane: its shape in each piece; parts silenced hatched, turned up or down tinted; muted, faint.
    The music's lane shows the music where it plays in the saved file, and can be dragged along."""

    def __init__(self, tv: TimeView, music: bool = False):
        super().__init__(tv, AUDIO_H)
        self.music = music
        self.peaks: list[float] = []
        self.step = 0.05
        self.parts: list = []
        self.off = False

    def set_levels(self, rows: list, step: float):
        self.step = step
        self.peaks = [min(1.0, max(0.0, (max(r[0], r[1]) + 60) / 60)) for r in rows]
        self._dirty()

    def set_parts(self, parts: list):
        self.parts = list(parts)
        self._dirty()

    def set_off(self, off: bool):
        if off != self.off:
            self.off = off
            self._dirty()

    def pieces_shown(self) -> bool:
        return not self.music

    def _bars(self, p, r, x0: float, x1: float, src_of):
        k = theme.tokens()
        n = len(self.peaks)
        if not n:
            return
        mid = r.center().y()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.alpha(k.text2, .35 if self.off else .85))
        tv = self.tv
        x = max(x0, 0.0)
        end = min(x1, float(self.width()))
        while x < end:
            t0 = src_of(tv.t(x))
            t1 = src_of(tv.t(x + 2))
            if t0 is not None and t1 is not None and t1 < t0:   # (a piece played backwards)
                t0, t1 = t1, t0
            if t0 is not None and t1 is not None and t0 >= 0:
                i0 = int(t0 / self.step)
                i1 = max(i0 + 1, int(t1 / self.step))
                if i0 < n:
                    v = max(self.peaks[i0:min(i1, n)] or [0.0])
                    g = 1.0
                    for a, b, pg in self.parts:
                        if a <= t0 <= b:
                            g = pg
                    hh = max(1.0, min(1.0, v * (g ** 0.5)) * (r.height() - 6))
                    p.drawRect(QRectF(x, mid - hh / 2, 1.3, hh))
            x += 2

    def content(self, p, r, i, s):
        tv = self.tv
        k = theme.tokens()
        if self.music:
            self._music(p, r)
            return
        piece = tv.seq.pieces[i]
        if piece.hold:                                      # a still: no sound
            return
        self._bars(p, r, r.left(), r.right(), lambda t: piece.src(t - s))
        for a, b, g in self.parts:                          # changed parts of this track, where this piece shows them
            lo, hi = max(a, piece.a), min(b, piece.b)
            if hi - lo <= 0.001:
                continue
            x0, x1 = sorted((piece.off(lo), piece.off(hi)))
            pr = QRectF(tv.x(s + x0), r.top(), max(2.0, (x1 - x0) * tv.pps), r.height())
            if g <= 0:
                p.fillRect(pr, theme.alpha(k.bad, 0.12))
                hatch(p, pr, theme.alpha(k.bad, 0.5), 6)
            else:
                p.fillRect(pr, theme.alpha(k.accent if g > 1 else k.info, 0.18))

    def _music(self, p, r):
        tv = self.tv
        k = theme.tokens()
        spans = tv.seq.out_spans()
        if not spans or tv.music_start is None:
            return
        for lo, hi, at in spans:
            # where the music is heard in this part of the saved file
            m0 = at - tv.music_start
            m1 = at + (hi - lo) - tv.music_start
            if m1 <= 0:
                continue
            a = lo + max(0.0, -m0)
            x0, x1 = tv.x(a), tv.x(hi)
            box = QRectF(x0 + 0.5, r.top(), max(1.0, x1 - x0 - 1), r.height())
            path = QPainterPath()
            path.addRoundedRect(box, 4, 4)
            p.save()
            p.setClipPath(path)
            p.fillRect(box, theme.alpha(k.info, .14))
            self._bars(p, box, x0, x1, lambda t, lo=lo, at=at: at + (t - lo) - tv.music_start)
            p.restore()
            p.setPen(QPen(theme.alpha(k.info, .7), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(box, 4, 4)

    # the music's lane: dragged along, it starts later or earlier
    def mousePressEvent(self, e):
        if not self.music:
            return super().mousePressEvent(e)
        tv = self.tv
        if e.button() == Qt.MouseButton.RightButton:
            tv.contextWanted.emit(self, -1, tv.t(e.position().x()), e.globalPosition().toPoint())
            return
        if e.button() == Qt.MouseButton.LeftButton:
            self._mdrag = (e.position().x(), tv.music_start)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        if not self.music:
            return super().mouseMoveEvent(e)
        d = getattr(self, "_mdrag", None)
        if d is None:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            return
        tv = self.tv
        tv.music_start = max(0.0, d[1] + (e.position().x() - d[0]) / tv.pps)
        self._dirty()

    def mouseReleaseEvent(self, e):
        if not self.music:
            return super().mouseReleaseEvent(e)
        d = getattr(self, "_mdrag", None)
        self._mdrag = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        if d is not None:
            if abs(e.position().x() - d[0]) < 3:
                self.tv._click_seek(self.tv.t(e.position().x()))
            else:
                self.tv.musicMoved.emit(self.tv.music_start)


class SoundsLane(AudioLane):
    """The sound effects: each a block where it's heard in the saved file, its name on it; dragged along, it's heard
    later or earlier; right-clicked, its menu."""

    def __init__(self, tv: TimeView):
        super().__init__(tv, music=True)
        self.sounds: list = []                  # [edits.Sound]
        self._sdrag = None

    def set_sounds(self, sounds: list):
        self.sounds = list(sounds)
        self._dirty()

    def _box(self, i: int) -> QRectF | None:
        snd = self.sounds[i]
        tv = self.tv
        t0 = tv.seq.from_out(snd.at) if tv.seq.pieces else snd.at
        if t0 is None:
            return None
        n = snd.length if snd.length > 0 else 1.0
        x0 = tv.x(t0)
        return QRectF(x0, 6.5, max(10.0, n * tv.pps), self.height() - 13)

    def content(self, p, r, i, s):
        k = theme.tokens()
        f = theme.font("Caption")
        p.setFont(f)
        for j in range(len(self.sounds)):
            box = self._box(j)
            if box is None or box.right() < 0 or box.left() > self.width():
                continue
            col = k.good
            p.setPen(QPen(theme.alpha(col, .45 if self.off else .9), 1))
            p.setBrush(theme.alpha(col, .10 if self.off else .22))
            p.drawRoundedRect(box, 4, 4)
            if box.width() > 24:
                p.setPen(QPen(k.text3 if self.off else k.text, 1))
                name = Path(self.sounds[j].path).stem
                p.drawText(box.adjusted(6, 0, -4, 0), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                           p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, int(box.width() - 10)))

    def _hit(self, x: float) -> int:
        for j in range(len(self.sounds) - 1, -1, -1):
            box = self._box(j)
            if box is not None and box.left() - 3 <= x <= box.right() + 3:
                return j
        return -1

    def mousePressEvent(self, e):
        tv = self.tv
        x = e.position().x()
        j = self._hit(x)
        if e.button() == Qt.MouseButton.RightButton:
            if j >= 0:
                tv.soundMenu.emit(j, e.globalPosition().toPoint())
            return
        if e.button() == Qt.MouseButton.LeftButton:
            if j < 0:
                tv._click_seek(tv.t(x))
                return
            self._sdrag = (j, x, self.sounds[j].at)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        d = self._sdrag
        x = e.position().x()
        if d is None:
            self.setCursor(Qt.CursorShape.OpenHandCursor if self._hit(x) >= 0 else Qt.CursorShape.ArrowCursor)
            return
        j, x0, at0 = d
        tv = self.tv
        snd = self.sounds[j]
        t0 = tv.seq.from_out(at0) if tv.seq.pieces else at0
        t = max(0.0, (t0 or 0.0) + (x - x0) / tv.pps)
        new = tv.seq.to_out(t) if tv.seq.pieces else t
        if new is None:                                 # in a piece left out: the next moment that's saved
            new = snd.at
        self.sounds[j] = type(snd)(snd.path, max(0.0, new), snd.gain, snd.length)
        self._dirty()

    def mouseReleaseEvent(self, e):
        d, self._sdrag = self._sdrag, None
        if d is None:
            return
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        j = d[0]
        if abs(e.position().x() - d[1]) < 3:
            self.sounds[j] = type(self.sounds[j])(self.sounds[j].path, d[2], self.sounds[j].gain, self.sounds[j].length)
            self.tv._click_seek(self.tv.t(e.position().x()))
        else:
            self.tv.soundMoved.emit(j, self.sounds[j].at)


# ---------------------------------------------------------------- the ruler

class Ruler(QWidget):
    """Time along the timeline, In and Out (dragged to move them), markers, and the playhead (dragged to scrub;
    with Shift it snaps)."""

    def __init__(self, tv: TimeView):
        super().__init__()
        self.tv = tv
        self.setFixedHeight(RULER_H)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._drag: str | None = None
        self._before = None
        tv.changed.connect(self.update)
        tv.overlay.connect(self.update)
        theme.notifier.changed.connect(self.update)

    def resizeEvent(self, e):
        self.tv.set_width(self.width())
        super().resizeEvent(e)

    def _step(self) -> tuple[float, bool]:
        """The time between labels, and whether they count frames."""
        tv = self.tv
        fps = max(1.0, tv.fps)
        for f in (1, 2, 5, 10, 15, 30):
            st = f / fps
            if st * tv.pps >= 70 and st < 1:
                return st, True
        for st in (0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600):
            if st * tv.pps >= 70:
                return st, st < 1
        return 3600, False

    def paintEvent(self, e):
        tv = self.tv
        seq = tv.seq
        k = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), k.panel)
        h = self.height()
        p.setPen(QPen(k.line, 1))
        p.drawLine(QPointF(0, h - 0.5), QPointF(self.width(), h - 0.5))
        if seq.has_range():                                     # In…Out
            xa, xb = tv.x(seq.inn), tv.x(seq.out_t)
            band = QRectF(xa, h - 9, xb - xa, 7)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.alpha(k.accent, .35))
            p.drawRoundedRect(band, 2, 2)
            pen = QPen(k.accent, 2)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            p.setPen(pen)
            p.drawPolyline([QPointF(xa + 5, h - 13), QPointF(xa + 1, h - 13), QPointF(xa + 1, h - 1)])
            p.drawPolyline([QPointF(xb - 5, h - 13), QPointF(xb - 1, h - 13), QPointF(xb - 1, h - 1)])
        cap = theme.font("Caption")
        cap.setPixelSize(10)
        p.setFont(cap)
        step, frames = self._step()
        if seq.length:
            first = math.floor(tv.left / step) * step
            t = first
            end = tv.t(self.width())
            while t <= end + step:
                x = tv.x(t)
                if 0 <= t <= seq.length + 1e-6:
                    p.setPen(QPen(k.text3, 1))
                    p.drawLine(QPointF(x, h - 8), QPointF(x, h - 1))
                    p.setPen(QPen(k.text2, 1))
                    p.drawText(QRectF(x + 3, 1, 90, h - 12), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                               clock(t, tv.fps if frames else 0.0))
                    for q in range(1, 5):
                        xq = tv.x(t + step * q / 5)
                        if t + step * q / 5 <= seq.length:
                            p.setPen(QPen(theme.alpha(k.text3, .6), 1))
                            p.drawLine(QPointF(xq, h - 4), QPointF(xq, h - 1))
                t += step
            xe = tv.x(seq.length)
            if xe < self.width():                               # the end
                p.setPen(QPen(k.text3, 1, Qt.PenStyle.DotLine))
                p.drawLine(QPointF(xe, 2), QPointF(xe, h - 1))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(k.info)
        for m in tv.markers:
            for i in seq.holding(m):
                x = tv.x(seq.seq_of(i, m))
                tri = QPainterPath()
                tri.moveTo(x - 5, h - 11)
                tri.lineTo(x + 5, h - 11)
                tri.lineTo(x, h - 4)
                tri.closeSubpath()
                p.drawPath(tri)
        if tv.guide is not None and tv.guide[1] in ("snap", "insert"):
            x = tv.x(tv.guide[0])
            p.setPen(QPen(k.accent, 1.5))
            p.drawLine(QPointF(x, 0), QPointF(x, h))
        x = tv.x(tv.pos)
        if -8 <= x <= self.width() + 8:
            p.setPen(QPen(k.text, 1.5))
            p.drawLine(QPointF(x, 8), QPointF(x, h))
            head = QPainterPath()
            head.addRoundedRect(QRectF(x - 6, 1, 12, 9), 3, 3)
            head.moveTo(x - 6, 8)
            head.lineTo(x, 14)
            head.lineTo(x + 6, 8)
            head.closeSubpath()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(k.text)
            p.drawPath(head.simplified())

    def _which(self, x: float) -> str:
        seq = self.tv.seq
        if seq.has_range():
            if abs(x - self.tv.x(seq.inn)) <= 6:
                return "in"
            if abs(x - self.tv.x(seq.out_t)) <= 6:
                return "out"
        return "pos"

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or not self.tv.seq.pieces:
            return
        self._drag = self._which(e.position().x())
        self._before = self.tv.state()
        self._apply(e)

    def mouseMoveEvent(self, e):
        if self._drag:
            self._apply(e)
        else:
            w = self._which(e.position().x())
            self.setCursor(Qt.CursorShape.SizeHorCursor if w != "pos" else Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, e):
        d, self._drag = self._drag, None
        if d in ("in", "out") and self._before is not None:
            self.tv.commit(self._before, tr("Mark In") if d == "in" else tr("Mark Out"))
        self.tv.guide = None
        self.tv.overlay.emit()

    def _apply(self, e):
        tv = self.tv
        t = max(0.0, min(tv.t(e.position().x()), tv.seq.length))
        shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if self._drag == "pos":
            if shift:
                t, snapped = tv.snapped(t, tv.targets(skip_pos=True), force=True)
                tv.guide = (t, "snap") if snapped else None
            tv._click_seek(t)
        else:
            t, snapped = tv.snapped(t, tv.targets())
            tv.guide = (t, "snap") if snapped else None
            if self._drag == "in":
                tv.seq.set_in(min(t, tv.seq.out_t - tv.seq.min))
            else:
                tv.seq.set_out(max(t, tv.seq.inn + tv.seq.min))
            tv.bump()

    def wheelEvent(self, e):
        a = e.angleDelta()
        if not self.tv.wheel(e.position().x(), a.y(), a.x(), e.modifiers()):
            e.ignore()


# ---------------------------------------------------------------- the bar that scrolls and zooms

class ZoomBar(QWidget):
    """The whole timeline small, the part in sight as a handle: dragged, it scrolls; its round ends, dragged, zoom."""

    def __init__(self, tv: TimeView):
        super().__init__()
        self.tv = tv
        self.setFixedHeight(ZOOM_H)
        self.setMouseTracking(True)
        self.setToolTip(tr("Drag to scroll; drag a round end to zoom"))
        self._drag = None
        tv.changed.connect(self.update)
        tv.overlay.connect(self.update)
        theme.notifier.changed.connect(self.update)

    def _thumb(self) -> QRectF:
        tv = self.tv
        n = max(0.5, tv.seq.length)
        w = max(1.0, self.width() - 2)
        a = 1 + min(1.0, tv.left / n) * w
        b = 1 + min(1.0, (tv.left + tv.visible) / n) * w
        return QRectF(a, 2, max(16.0, b - a), self.height() - 4)

    def paintEvent(self, e):
        k = theme.tokens()
        tv = self.tv
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), k.panel)
        track = QRectF(1, 4, self.width() - 2, self.height() - 8)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(k.field)
        p.drawRoundedRect(track, 3, 3)
        n = max(0.5, tv.seq.length)
        if tv.seq.has_range():
            a = 1 + tv.seq.inn / n * (self.width() - 2)
            b = 1 + tv.seq.out_t / n * (self.width() - 2)
            p.setBrush(theme.alpha(k.accent, .25))
            p.drawRoundedRect(QRectF(a, 4, b - a, self.height() - 8), 2, 2)
        th = self._thumb()
        p.setBrush(theme.alpha(k.text2, .30 if not self._drag else .45))
        p.drawRoundedRect(th, th.height() / 2, th.height() / 2)
        p.setBrush(k.text2)
        for cx in (th.left() + 5, th.right() - 5):
            p.drawEllipse(QPointF(cx, th.center().y()), 3, 3)
        x = 1 + tv.pos / n * (self.width() - 2)
        p.setPen(QPen(k.text, 1.5))
        p.drawLine(QPointF(x, 1), QPointF(x, self.height() - 1))

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        tv = self.tv
        x = e.position().x()
        th = self._thumb()
        if abs(x - th.left()) <= 8:
            self._drag = ("a", x, tv.left, tv.left + tv.visible)
        elif abs(x - th.right()) <= 8:
            self._drag = ("b", x, tv.left, tv.left + tv.visible)
        else:
            if not th.contains(QPointF(x, th.center().y())):
                n = max(0.5, tv.seq.length)
                tv.scroll_to(x / max(1, self.width()) * n - tv.visible / 2)
            self._drag = ("move", x, tv.left, tv.left + tv.visible)
        self.update()

    def mouseMoveEvent(self, e):
        tv = self.tv
        x = e.position().x()
        if not self._drag:
            th = self._thumb()
            self.setCursor(Qt.CursorShape.SizeHorCursor if min(abs(x - th.left()), abs(x - th.right())) <= 8
                           else Qt.CursorShape.ArrowCursor)
            return
        kind, x0, a0, b0 = self._drag
        n = max(0.5, tv.seq.length)
        dt = (x - x0) / max(1, self.width() - 2) * n
        if kind == "move":
            tv.scroll_to(a0 + dt)
            return
        a, b = (a0 + dt, b0) if kind == "a" else (a0, b0 + dt)
        if b - a < tv.width / MAX_PPS:
            return
        a, b = max(0.0, a), min(n, b)
        tv.pps = max(tv.fit_pps(), min(MAX_PPS, tv.width / max(1e-6, b - a)))
        tv.fitted = tv.pps <= tv.fit_pps() * 1.001
        tv.left = 0.0 if tv.fitted else a
        tv._clamp()
        tv.bump()

    def mouseReleaseEvent(self, e):
        self._drag = None
        self.update()

    def wheelEvent(self, e):
        a = e.angleDelta()
        if not self.tv.wheel(e.position().x(), a.y(), a.x(), e.modifiers()):
            e.ignore()


# ---------------------------------------------------------------- the tools

class ToolColumn(QWidget):
    """The tools, one above the other, as in Premiere's Tools panel; the one in use lit."""

    def __init__(self, tv: TimeView, settings):
        super().__init__()
        self.tv = tv
        self.s = settings
        self.setObjectName("toolColumn")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 6, 4, 6)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QToolButton] = {}
        for key, name, setting, ic, tip in TOOLS:
            b = tool_button(ic, "", checkable=True)
            b.setAccessibleName(tr("{name} tool", name=name))
            b.clicked.connect(lambda _=False, k=key: tv.set_tool(k))
            self.group.addButton(b)
            self.buttons[key] = b
            lay.addWidget(b)
        lay.addStretch(1)
        self.buttons["select"].setChecked(True)
        tv.toolChanged.connect(lambda k: self.buttons[k].setChecked(True))
        self.tips()

    def tips(self):
        from . import hotkeys
        for key, name, setting, _ic, tip in TOOLS:
            self.buttons[key].setToolTip(theme.tip(f"{name}: {tip}", hotkeys.tip(self.s, setting)))


# ---------------------------------------------------------------- the playhead's time, typed

class TimecodeEdit(QLineEdit):
    """The playhead's time as Premiere shows it under the picture: hours:minutes:seconds:frames, in the accent colour.
    Click it and type a time (00:00:12:30, 1:23.5, 83, or +2 / -2 from here): Enter goes there, Esc leaves it."""
    entered = Signal(float)

    def __init__(self):
        super().__init__()
        from . import look
        self.setObjectName("timecode")
        self.fps = 60.0
        self.now = 0.0
        self.setFont(look.tabular("Subtitle"))
        self.setFrame(False)
        self.setMaxLength(24)
        self.setAccessibleName(tr("Playhead time"))
        self.setToolTip(tr("Where the playhead is (hours:minutes:seconds:frames). Click and type a time to go there: "
                        "00:00:12:30, 1:23.5, or +2 for two seconds on"))
        self.setFixedWidth(self.fontMetrics().horizontalAdvance("00:00:00:00") + 22)
        self.setText(sq.timecode(0.0, self.fps))
        self.returnPressed.connect(self._enter)
        self._style()
        theme.notifier.changed.connect(self._style)

    def _style(self):
        k = theme.tokens()
        self.setStyleSheet(
            f"QLineEdit#timecode {{ background: transparent; border: 1px solid transparent; border-radius: 6px; "
            f"padding: 1px 6px; color: {k.accentText.name()}; }}"
            f"QLineEdit#timecode:hover {{ border-color: {k.border.name()}; }}"
            f"QLineEdit#timecode:focus {{ background: {k.field.name()}; border-color: {k.accent.name()}; "
            f"color: {k.text.name()}; }}")

    def set_time(self, t: float, fps: float | None = None):
        if fps:
            self.fps = fps
        self.now = t
        if not self.hasFocus():
            text = sq.timecode(t, self.fps)
            if text != self.text():
                self.setText(text)

    def _revert(self):
        self.setText(sq.timecode(self.now, self.fps))

    def _enter(self):
        t = sq.parse_time(self.text(), self.fps, self.now)
        self.clearFocus()
        self._revert()
        if t is not None:
            self.entered.emit(max(0.0, t))

    def event(self, e):
        # Esc and Enter are the box's own while it's being typed in (Esc doesn't close the clip)
        if e.type() == QEvent.Type.ShortcutOverride and e.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Return,
                                                                     Qt.Key.Key_Enter):
            e.accept()
            return True
        return super().event(e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.clearFocus()
            self._revert()
            return
        super().keyPressEvent(e)

    def focusInEvent(self, e):
        super().focusInEvent(e)
        QTimer.singleShot(0, self.selectAll)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self._revert()


# ---------------------------------------------------------------- the panel

class _Corner(QWidget):
    """Beside the ruler, over the headers: In, Out and how long the part saved is."""

    def __init__(self, tv: TimeView):
        super().__init__()
        self.tv = tv
        self.setFixedSize(HEADER_W, RULER_H)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 8, 0)
        self.text = theme.label("", "Caption", "dim")
        lay.addWidget(self.text)
        tv.changed.connect(self.refresh)

    def refresh(self):
        seq = self.tv.seq
        if not seq.pieces:
            self.text.setText("")
            return
        n = len(seq.pieces)
        out = seq.out_length()
        bits = [trn("{n} piece", "{n} pieces", n)] if n > 1 else []
        bits.append(tr("{out:.1f} s saved", out=out))
        self.text.setText("  ·  ".join(bits))


class VideoHeader(QWidget):
    """V1's header."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(HEADER_W, VIDEO_H)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 0, 8, 0)
        lay.setSpacing(8)
        lay.addWidget(track_badge(tr("V1")))
        ic = QLabel()
        ic.setPixmap(theme.icon("film", "dim").pixmap(16, 16))
        lay.addWidget(ic)
        lay.addWidget(theme.label(tr("Picture"), "Body"))
        lay.addStretch(1)


def track_badge(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("trackBadge")
    lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lab.setFixedSize(26, 18)
    f = theme.font("Caption")
    f.setBold(True)
    lab.setFont(f)
    lab.setStyleSheet("QLabel#trackBadge { border-radius: 4px; background: palette(mid); }")
    return lab


class TimelinePanel(QWidget):
    """Tools on the left; above the lanes a row of what's done most (snapping, markers, cut, leave out, delete,
    undo, zoom); the ruler; V1; the sound tracks' rows (each a header and a lane: the mixer's), scrolling when
    there are many; and the bar that scrolls and zooms."""

    def __init__(self, tv: TimeView, settings, mixer: QWidget, toolbar: QWidget):
        super().__init__()
        self.tv = tv
        self.setObjectName("timelinePanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.tools = ToolColumn(tv, settings)
        outer.addWidget(self.tools)
        line = QFrame()
        line.setObjectName("vline")
        line.setFixedWidth(1)
        line.setStyleSheet("background: palette(mid);")
        outer.addWidget(line)
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        outer.addLayout(right, 1)
        right.addWidget(toolbar)
        self.rows_fixed: list[QHBoxLayout] = []

        def row(left: QWidget, lane: QWidget) -> QWidget:
            w = QWidget()
            lay = QHBoxLayout(w)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(0)
            lay.addWidget(left)
            lay.addWidget(lane, 1)
            self.rows_fixed.append(lay)
            return w

        self.ruler = Ruler(tv)
        self.corner = _Corner(tv)
        right.addWidget(row(self.corner, self.ruler))
        self.video_header = VideoHeader()
        self.video_lane = VideoLane(tv)
        self.video_row = row(self.video_header, self.video_lane)
        right.addWidget(self.video_row)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("laneScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(mixer)
        right.addWidget(self.scroll, 1)
        spacer = QWidget()
        spacer.setFixedSize(HEADER_W, ZOOM_H)
        self.zoombar = ZoomBar(tv)
        right.addWidget(row(spacer, self.zoombar))
        self.scroll.verticalScrollBar().rangeChanged.connect(lambda *_: self._margins())

    def _margins(self):
        """The lanes outside the scrolling part as wide as those in it, the scroll bar or not."""
        bar = self.scroll.verticalScrollBar()
        m = bar.sizeHint().width() if bar.maximum() > 0 else 0
        for lay in self.rows_fixed:
            lay.setContentsMargins(0, 0, m, 0)

    def set_picture(self, on: bool):
        self.video_row.setVisible(on)
