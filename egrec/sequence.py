"""The clip editor's timeline, as Premiere Pro and other editors have it: the recording cut into pieces laid end to end,
in any order. A piece is a stretch of the recording (a…b, in its time); the timeline's own time ("sequence time") runs
through the pieces one after another. Pieces can be cut, deleted (the rest moves up: no gaps), trimmed at either end
(the rest moves with it), rolled (the cut between two pieces moved, the length kept), slipped (another stretch of the
recording, the length kept), moved, duplicated, and left out (kept in sight, not played or saved). The part saved runs
from the In mark to the Out mark. Every change can be undone.

No Qt here: the editor's widgets (timeline.py) show it and change it, the exporter saves the parts() it gives."""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from .i18n import tr

MIN = 1 / 60            # the shortest piece, seconds, until the frame rate is known: a frame
EPS = 1e-4
_ids = itertools.count(1)


@dataclass
class Piece:
    a: float                                    # where it starts in the recording
    b: float                                    # where it ends there
    on: bool = True                             # False: left out (shown, not played or saved)
    uid: int = field(default_factory=lambda: next(_ids))

    @property
    def length(self) -> float:
        return self.b - self.a


class Sequence:
    def __init__(self, duration: float = 0.0):
        self.duration = 0.0
        self.pieces: list[Piece] = []
        self.inn = 0.0
        self.out: float | None = None           # None: the end, wherever it is
        self.min = MIN                          # the shortest piece: a frame
        self.reset(duration)

    def set_fps(self, fps: float):
        """Pieces as short as a frame (and no shorter)."""
        self.min = 0.999 / fps if fps and fps > 0 else MIN

    def reset(self, duration: float):
        """The whole recording in one piece, no In or Out."""
        self.duration = max(0.0, float(duration))
        self.pieces = [Piece(0.0, self.duration)] if self.duration > 0 else []
        self.inn, self.out = 0.0, None

    def set_duration(self, d: float):
        """The recording turned out longer or shorter (the player knows better than the file's notes): a single
        untouched piece follows it; otherwise pieces are kept inside it."""
        d = max(0.0, float(d))
        if abs(d - self.duration) < 0.01:
            return
        whole = len(self.pieces) == 1 and self.pieces[0].a < EPS and abs(self.pieces[0].b - self.duration) < 0.01
        self.duration = d
        if whole or not self.pieces:
            self.pieces = [Piece(0.0, d, self.pieces[0].on if self.pieces else True,
                                 self.pieces[0].uid if self.pieces else next(_ids))] if d > 0 else []
            return
        keep = []
        for p in self.pieces:
            p.b = min(p.b, d)
            if p.length >= self.min:
                keep.append(p)
        self.pieces = keep or [Piece(0.0, d)]
        self._clamp()

    # ---------------------------------------------------------------- where things are
    @property
    def length(self) -> float:
        return sum(p.length for p in self.pieces)

    def starts(self) -> list[float]:
        out, t = [], 0.0
        for p in self.pieces:
            out.append(t)
            t += p.length
        return out

    def span(self, i: int) -> tuple[float, float]:
        """Piece i in the timeline's time."""
        s = sum(p.length for p in self.pieces[:i])
        return s, s + self.pieces[i].length

    def index_at(self, t: float) -> int:
        """The piece at a moment of the timeline (at a cut: the one starting there; past the end: the last)."""
        if not self.pieces:
            return -1
        s = 0.0
        for i, p in enumerate(self.pieces):
            if t < s + p.length - EPS:
                return i
            s += p.length
        return len(self.pieces) - 1

    def src_at(self, t: float) -> tuple[int, float]:
        """(piece, the moment of the recording) shown at a moment of the timeline."""
        i = self.index_at(t)
        if i < 0:
            return -1, 0.0
        s, e = self.span(i)
        p = self.pieces[i]
        return i, p.a + max(0.0, min(p.length, t - s))

    def seq_of(self, i: int, src: float) -> float:
        """A moment of the recording inside piece i, in the timeline's time."""
        s, _e = self.span(i)
        p = self.pieces[i]
        return s + max(0.0, min(p.length, src - p.a))

    def holding(self, src: float) -> list[int]:
        """The pieces that show this moment of the recording."""
        return [i for i, p in enumerate(self.pieces) if p.a - EPS <= src <= p.b + EPS]

    def cuts(self) -> list[float]:
        """The cuts between pieces, in the timeline's time."""
        return self.starts()[1:]

    def edit_points(self) -> list[float]:
        return [0.0] + self.cuts() + [self.length] if self.pieces else []

    def by_uid(self, uid: int) -> int:
        return next((i for i, p in enumerate(self.pieces) if p.uid == uid), -1)

    @property
    def out_t(self) -> float:
        return self.length if self.out is None else min(self.out, self.length)

    def has_range(self) -> bool:
        return self.inn > EPS or self.out is not None

    def is_whole(self) -> bool:
        """Untouched: the whole recording in one piece, no In or Out."""
        return (len(self.pieces) == 1 and self.pieces[0].on and self.pieces[0].a < EPS and
                abs(self.pieces[0].b - self.duration) < 0.01 and not self.has_range())

    # ---------------------------------------------------------------- what's saved
    def parts(self) -> list[tuple[float, float]]:
        """The stretches of the recording saved, in order: the pieces between In and Out, those left out skipped;
        neighbours that follow on in the recording joined."""
        out: list[list[float]] = []
        lo, hi = self.inn, self.out_t
        s = 0.0
        for p in self.pieces:
            e = s + p.length
            if p.on and e > lo + EPS and s < hi - EPS:
                a = p.a + max(0.0, lo - s)
                b = p.b - max(0.0, e - hi)
                if b - a >= self.min * 0.5:
                    if out and abs(out[-1][1] - a) < 1e-3:
                        out[-1][1] = b
                    else:
                        out.append([a, b])
            s = e
        return [(a, b) for a, b in out]

    def out_length(self) -> float:
        return sum(b - a for a, b in self.parts())

    def to_out(self, t: float) -> float | None:
        """A moment of the timeline in the saved file's time (None: outside In…Out, or left out)."""
        if t < self.inn - EPS or t > self.out_t + EPS:
            return None
        at, s = 0.0, 0.0
        for p in self.pieces:
            e = s + p.length
            lo, hi = max(s, self.inn), min(e, self.out_t)
            if p.on and hi > lo:
                if lo - EPS <= t <= hi + EPS:
                    return at + (t - lo)
                at += hi - lo
            elif s - EPS <= t < e - EPS:
                return None
            s = e
        return None

    def out_spans(self) -> list[tuple[float, float, float]]:
        """The parts saved as (timeline start, timeline end, the saved file's time at the start)."""
        out, at, s = [], 0.0, 0.0
        for p in self.pieces:
            e = s + p.length
            lo, hi = max(s, self.inn), min(e, self.out_t)
            if p.on and hi > lo + EPS:
                out.append((lo, hi, at))
                at += hi - lo
            s = e
        return out

    def from_out(self, t_out: float) -> float | None:
        """A moment of the saved file, in the timeline's time."""
        for lo, hi, at in self.out_spans():
            if at - EPS <= t_out <= at + (hi - lo) + EPS:
                return lo + (t_out - at)
        return None

    def played(self) -> list[tuple[float, float]]:
        """What the player plays: every piece in order (those left out too: they're skipped as it plays, and shown
        when the playhead is on one), neighbours that carry on in the recording joined. Its time is the timeline's."""
        out: list[list[float]] = []
        for p in self.pieces:
            if out and abs(out[-1][1] - p.a) < 1e-4:
                out[-1][1] = p.b
            else:
                out.append([p.a, p.b])
        return [(a, b) for a, b in out]

    def is_plain(self) -> bool:
        """Played, it's the recording as it is."""
        got = self.played()
        return len(got) == 1 and got[0][0] < EPS and abs(got[0][1] - self.duration) < 0.01

    def map_parts(self, parts: list) -> list[tuple[float, float, float]]:
        """A track's parts turned up, down or silenced ([(a, b, gain)] in the recording's time) where the timeline
        shows them, for the player."""
        out = []
        s = 0.0
        for p in self.pieces:
            for a, b, g in parts:
                lo, hi = max(float(a), p.a), min(float(b), p.b)
                if hi - lo > 1e-4:
                    out.append((s + lo - p.a, s + hi - p.a, g))
            s += p.length
        return out

    def save(self) -> dict | None:
        """For the clip's notes (None when untouched)."""
        if self.is_whole():
            return None
        return {"pieces": [[round(p.a, 4), round(p.b, 4), p.on] for p in self.pieces], "in": round(self.inn, 4),
                "out": None if self.out is None else round(self.out, 4)}

    def load(self, data) -> bool:
        """The timeline kept in the clip's notes, if it fits the recording."""
        try:
            pieces = [Piece(max(0.0, float(a)), min(self.duration, float(b)), bool(on)) for a, b, on in data["pieces"]]
            pieces = [p for p in pieces if p.length >= self.min - EPS]
            if not pieces:
                return False
            self.pieces = pieces
            self.inn = max(0.0, float(data.get("in") or 0.0))
            out = data.get("out")
            self.out = None if out is None else float(out)
            self._clamp()
            return True
        except (KeyError, TypeError, ValueError):
            return False

    # ---------------------------------------------------------------- changes (each says whether anything changed)
    def cut(self, t: float) -> bool:
        i = self.index_at(t)
        if i < 0:
            return False
        s, e = self.span(i)
        p = self.pieces[i]
        off = t - s
        if off < self.min - EPS or p.length - off < self.min - EPS:
            return False
        self.pieces[i:i + 1] = [Piece(p.a, p.a + off, p.on, p.uid), Piece(p.a + off, p.b, p.on)]
        return True

    def delete(self, uids) -> str:
        """Deletes pieces; the rest moves up. Returns why not ("" when done)."""
        uids = set(uids)
        rest = [p for p in self.pieces if p.uid not in uids]
        if len(rest) == len(self.pieces):
            return tr("Select a piece first: click it in the timeline.")
        if not rest:
            return tr("One piece at least has to stay.")
        self.pieces = rest
        self._clamp()
        return ""

    def delete_range(self, lo: float, hi: float) -> str:
        """Takes lo…hi out of the timeline (Extract): the rest moves up."""
        lo, hi = max(0.0, lo), min(self.length, hi)
        if hi - lo < self.min:
            return tr("Mark In and Out around what to take out first.")
        if lo < EPS and hi > self.length - EPS:
            return tr("That's all of it: something has to stay.")
        self.cut(lo)
        self.cut(hi)
        gone = [p.uid for i, p in enumerate(self.pieces)
                if self.span(i)[0] >= lo - EPS and self.span(i)[1] <= hi + EPS]
        why = self.delete(gone)
        if not why:
            self.inn, self.out = 0.0, None
        return why

    def trim_start(self, i: int, a: float) -> bool:
        """Piece i starts elsewhere in the recording; everything after it moves (a ripple trim)."""
        p = self.pieces[i]
        a = max(0.0, min(p.b - self.min, a))
        if abs(a - p.a) < EPS:
            return False
        p.a = a
        self._clamp()
        return True

    def trim_end(self, i: int, b: float) -> bool:
        p = self.pieces[i]
        b = max(p.a + self.min, min(self.duration, b))
        if abs(b - p.b) < EPS:
            return False
        p.b = b
        self._clamp()
        return True

    def roll_limits(self, i: int) -> tuple[float, float]:
        """How far the cut after piece i can move (a rolling edit): (earliest, latest), in seconds from where it is."""
        p, q = self.pieces[i], self.pieces[i + 1]
        lo = max(p.a + self.min - p.b, -q.a)
        hi = min(self.duration - p.b, q.b - self.min - q.a)
        return lo, hi

    def roll(self, i: int, d: float) -> bool:
        """The cut after piece i moved by d: piece i ends later, the next starts later (lengths change, the total
        doesn't)."""
        if not 0 <= i < len(self.pieces) - 1:
            return False
        lo, hi = self.roll_limits(i)
        d = max(lo, min(hi, d))
        if abs(d) < EPS:
            return False
        self.pieces[i].b += d
        self.pieces[i + 1].a += d
        return True

    def slip(self, i: int, d: float) -> bool:
        """Piece i shows another stretch of the recording, as long, at the same place."""
        p = self.pieces[i]
        d = max(-p.a, min(self.duration - p.b, d))
        if abs(d) < EPS:
            return False
        p.a += d
        p.b += d
        return True

    def move(self, uids, to: int) -> bool:
        """The pieces (in their order) put before the piece now at `to` among the rest (len(rest): at the end)."""
        uids = set(uids)
        moving = [p for p in self.pieces if p.uid in uids]
        rest = [p for p in self.pieces if p.uid not in uids]
        if not moving:
            return False
        to = max(0, min(len(rest), to))
        new = rest[:to] + moving + rest[to:]
        if [p.uid for p in new] == [p.uid for p in self.pieces]:
            return False
        self.pieces = new
        return True

    def duplicate(self, uids, to: int) -> list[int]:
        """Copies of the pieces put before the piece now at `to` (len(pieces): at the end); their uids."""
        uids = set(uids)
        copies = [Piece(p.a, p.b, p.on) for p in self.pieces if p.uid in uids]
        to = max(0, min(len(self.pieces), to))
        self.pieces[to:to] = copies
        return [p.uid for p in copies]

    def set_on(self, uids, on: bool) -> str:
        uids = set(uids)
        if not on and all(p.uid in uids or not p.on for p in self.pieces):
            return tr("One piece at least has to stay in.")
        changed = False
        for p in self.pieces:
            if p.uid in uids and p.on != on:
                p.on = on
                changed = True
        return "" if changed else "nothing"

    def set_in(self, t: float):
        self.inn = max(0.0, min(t, self.length - self.min))
        if self.out is not None and self.out < self.inn + self.min:
            self.out = None

    def set_out(self, t: float):
        t = max(self.min, min(t, self.length))
        self.out = None if t >= self.length - EPS else t
        if self.inn > t - self.min:
            self.inn = 0.0

    def clear_range(self):
        self.inn, self.out = 0.0, None

    def _clamp(self):
        n = self.length
        if self.out is not None and self.out >= n - EPS:
            self.out = None
        if self.inn > n - self.min:
            self.inn = 0.0
        if self.out is not None and self.out < self.inn + self.min:
            self.out = None

    # ---------------------------------------------------------------- undo
    def state(self) -> tuple:
        return tuple((p.a, p.b, p.on, p.uid) for p in self.pieces), self.inn, self.out

    def restore(self, st: tuple):
        pieces, self.inn, self.out = st
        self.pieces = [Piece(a, b, on, uid) for a, b, on, uid in pieces]


class History:
    """Undo and redo: whole states (small), the newest last."""

    def __init__(self, most: int = 200):
        self.most = most
        self.back: list[tuple] = []
        self.on: list[tuple] = []

    def clear(self):
        self.back, self.on = [], []

    def push(self, state: tuple, what: str):
        """Before a change: the state it changes, and what the change is (for Undo's name)."""
        self.back.append((state, what))
        del self.back[:-self.most]
        self.on.clear()

    def undo(self, now: tuple) -> tuple | None:
        if not self.back:
            return None
        state, what = self.back.pop()
        self.on.append((now, what))
        return state

    def redo(self, now: tuple) -> tuple | None:
        if not self.on:
            return None
        state, what = self.on.pop()
        self.back.append((now, what))
        return state

    def undo_name(self) -> str:
        return self.back[-1][1] if self.back else ""

    def redo_name(self) -> str:
        return self.on[-1][1] if self.on else ""


def snap(t: float, targets, within: float) -> float | None:
    """The nearest target within reach of t, or None."""
    best, gap = None, within
    for x in targets:
        d = abs(x - t)
        if d <= gap:
            best, gap = x, d
    return best


def timecode(t: float, fps: float) -> str:
    """Premiere's way: 00:00:12:34 (hours, minutes, seconds, frames)."""
    fps = max(1.0, fps or 60.0)
    n = int(round(max(0.0, t) * fps + 1e-6))
    per = int(round(fps))
    f = n % per
    s = n // per
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{f:0{len(str(per - 1))}d}"


def parse_time(text: str, fps: float, now: float = 0.0) -> float | None:
    """Typed in the timecode box: 00:00:12:34, 1:23, 1:23.5, 83.5, or +2 / -10 (seconds from here). None if it isn't a
    time."""
    s = text.strip().replace(",", ".").replace(";", ":")
    if not s:
        return None
    rel = s[0] in "+-"
    if rel:
        sign, s = (1 if s[0] == "+" else -1), s[1:].strip()
    try:
        bits = s.split(":")
        if len(bits) == 4:                                  # h:m:s:frames
            h, m, sec, f = (float(x) for x in bits)
            t = h * 3600 + m * 60 + sec + f / max(1.0, round(fps or 60.0))
        elif len(bits) == 3:
            h, m, sec = (float(x) for x in bits)
            t = h * 3600 + m * 60 + sec
        elif len(bits) == 2:
            m, sec = (float(x) for x in bits)
            t = m * 60 + sec
        else:
            t = float(bits[0])
    except ValueError:
        return None
    if t < 0:
        return None
    return now + sign * t if rel else t
