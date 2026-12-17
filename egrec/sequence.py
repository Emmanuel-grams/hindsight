"""The clip editor's timeline, as Premiere Pro and other editors have it: the recording cut into pieces laid end to end,
in any order. A piece is a stretch of the recording (a…b, in its time); the timeline's own time ("sequence time") runs
through the pieces one after another. Pieces can be cut, deleted (the rest moves up: no gaps), trimmed at either end
(the rest moves with it), rolled (the cut between two pieces moved, the length kept), slipped (another stretch of the
recording, the length kept), moved, duplicated, and left out (kept in sight, not played or saved). A piece can play
faster or slower, backwards, or be a still (a freeze frame): the timeline shows each as long as it plays. The part
saved runs from the In mark to the Out mark. Every change can be undone.

No Qt here: the editor's widgets (timeline.py) show it and change it, the exporter saves the parts() it gives."""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from .i18n import tr

MIN = 1 / 60            # the shortest piece, seconds, until the frame rate is known: a frame
EPS = 1e-4
SPEEDS = (0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0)
LONGEST_HOLD = 30.0     # a still, seconds at most
_ids = itertools.count(1)


class Part(tuple):
    """A stretch of the recording saved: (a, b) in its time, a pair like any other, and how it plays: speed (0.5:
    slowed to half), back (backwards, b to a), hold (more than 0: a still of the moment a, this many seconds). Equal
    to another only when it plays the same too."""

    def __new__(cls, a, b, speed: float = 1.0, back: bool = False, hold: float = 0.0):
        p = super().__new__(cls, (float(a), float(b)))
        p.speed = float(speed) if speed and float(speed) > 0 else 1.0
        p.back = bool(back)
        p.hold = max(0.0, float(hold or 0.0))
        return p

    @property
    def how(self) -> tuple:
        return self.speed, self.back, self.hold

    @property
    def plain(self) -> bool:
        return self.speed == 1.0 and not self.back and not self.hold

    @property
    def out_len(self) -> float:
        """How long it plays."""
        return self.hold if self.hold > 0 else (self[1] - self[0]) / self.speed

    def out_of(self, t: float) -> float | None:
        """Where a moment of the recording is, seconds into this part as it plays (None: not in it, or a still)."""
        a, b = self
        if self.hold or not a - 1e-6 <= t <= b + 1e-6:
            return None
        return max(0.0, (b - t) if self.back else (t - a)) / self.speed

    def __eq__(self, o):
        return tuple.__eq__(self, o) and self.how == getattr(o, "how", (1.0, False, 0.0))

    def __ne__(self, o):
        return not self.__eq__(o)

    def __hash__(self):
        return hash((tuple(self), self.how))

    def __reduce__(self):
        return Part, (self[0], self[1], self.speed, self.back, self.hold)

    def __repr__(self):
        extra = (f", speed={self.speed:g}" if self.speed != 1 else "") + (", back" if self.back else "") + \
            (f", hold={self.hold:g}" if self.hold else "")
        return f"Part({self[0]:g}, {self[1]:g}{extra})"


def as_part(x) -> Part:
    return x if isinstance(x, Part) else Part(x[0], x[1])


@dataclass
class Piece:
    a: float                                    # where it starts in the recording
    b: float                                    # where it ends there (a still: a frame after a)
    on: bool = True                             # False: left out (shown, not played or saved)
    uid: int = field(default_factory=lambda: next(_ids))
    speed: float = 1.0                          # how fast it plays: 0.5 slowed to half, 2 twice as fast
    back: bool = False                          # played backwards, b to a
    hold: float = 0.0                           # more than 0: a still of the moment a, this many seconds

    @property
    def length(self) -> float:
        """How long it is in the timeline: as long as it plays."""
        return self.hold if self.hold > 0 else (self.b - self.a) / self.speed

    @property
    def plain(self) -> bool:
        return self.speed == 1.0 and not self.back and not self.hold

    def src(self, off: float) -> float:
        """The moment of the recording shown off seconds into the piece."""
        if self.hold > 0:
            return self.a
        x = max(0.0, min(self.length, off)) * self.speed
        return self.b - x if self.back else self.a + x

    def off(self, src: float) -> float:
        """Where a moment of the recording is shown in the piece, seconds from its start (a still: its start)."""
        if self.hold > 0:
            return 0.0
        x = (self.b - src) if self.back else (src - self.a)
        return max(0.0, min(self.length, x / self.speed))

    def part(self, a: float | None = None, b: float | None = None, hold: float | None = None) -> Part:
        return Part(self.a if a is None else a, self.b if b is None else b, self.speed, self.back,
                    self.hold if hold is None else hold)

    def copy(self, **kw) -> "Piece":
        d = dict(a=self.a, b=self.b, on=self.on, speed=self.speed, back=self.back, hold=self.hold)
        d.update(kw)
        return Piece(**d)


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
        whole = len(self.pieces) == 1 and self.pieces[0].plain and self.pieces[0].a < EPS and \
            abs(self.pieces[0].b - self.duration) < 0.01
        self.duration = d
        if whole or not self.pieces:
            self.pieces = [Piece(0.0, d, self.pieces[0].on if self.pieces else True,
                                 self.pieces[0].uid if self.pieces else next(_ids))] if d > 0 else []
            return
        keep = []
        for p in self.pieces:
            if p.hold:
                p.a = min(p.a, max(0.0, d - self.min))
                p.b = min(d, p.a + self.min)
            else:
                p.b = min(p.b, d)
            if p.length >= self.min and p.b > p.a:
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
        return i, self.pieces[i].src(t - s)

    def seq_of(self, i: int, src: float) -> float:
        """A moment of the recording inside piece i, in the timeline's time."""
        s, _e = self.span(i)
        return s + self.pieces[i].off(src)

    def holding(self, src: float) -> list[int]:
        """The pieces that show this moment of the recording (as it plays: not stills)."""
        return [i for i, p in enumerate(self.pieces) if not p.hold and p.a - EPS <= src <= p.b + EPS]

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
        return (len(self.pieces) == 1 and self.pieces[0].on and self.pieces[0].plain and self.pieces[0].a < EPS and
                abs(self.pieces[0].b - self.duration) < 0.01 and not self.has_range())

    # ---------------------------------------------------------------- what's saved
    def parts(self) -> list[Part]:
        """The stretches of the recording saved, in order, as they play (Part): the pieces between In and Out, those
        left out skipped; neighbours played as they are that follow on in the recording joined."""
        out: list[Part] = []
        lo, hi = self.inn, self.out_t
        s = 0.0
        for p in self.pieces:
            e = s + p.length
            if p.on and e > lo + EPS and s < hi - EPS:
                o1, o2 = max(0.0, lo - s), min(p.length, hi - s)
                if p.hold:
                    if o2 - o1 >= self.min * 0.5:
                        out.append(p.part(hold=o2 - o1))
                    s = e
                    continue
                x, y = p.src(o1), p.src(o2)
                a, b = min(x, y), max(x, y)
                if b - a >= self.min * 0.5 * p.speed:
                    if p.plain and out and out[-1].plain and abs(out[-1][1] - a) < 1e-3:
                        out[-1] = Part(out[-1][0], b)
                    else:
                        out.append(p.part(a, b))
            s = e
        return out

    def out_length(self) -> float:
        return sum(hi - lo for lo, hi, _at in self.out_spans())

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

    def played(self) -> list[Part]:
        """What the player plays: every piece in order (those left out too: they're skipped as it plays, and shown
        when the playhead is on one), as Parts; neighbours played as they are that carry on in the recording joined.
        Its time is the timeline's (a piece slowed, backwards or still is played from a copy made so: the editor's)."""
        out: list[Part] = []
        for p in self.pieces:
            if p.plain and out and out[-1].plain and abs(out[-1][1] - p.a) < 1e-4:
                out[-1] = Part(out[-1][0], p.b)
            else:
                out.append(p.part())
        return out

    def is_plain(self) -> bool:
        """Played, it's the recording as it is."""
        got = self.played()
        return len(got) == 1 and got[0].plain and got[0][0] < EPS and abs(got[0][1] - self.duration) < 0.01

    def map_parts(self, parts: list) -> list[tuple[float, float, float]]:
        """A track's parts turned up, down or silenced ([(a, b, gain)] in the recording's time) where the timeline
        shows them, for the player (a still has no sound)."""
        out = []
        s = 0.0
        for p in self.pieces:
            if not p.hold:
                for a, b, g in parts:
                    lo, hi = max(float(a), p.a), min(float(b), p.b)
                    if hi - lo > 1e-4:
                        x, y = sorted((p.off(lo), p.off(hi)))
                        out.append((s + x, s + y, g))
            s += p.length
        out.sort()
        return out

    def save(self) -> dict | None:
        """For the clip's notes (None when untouched)."""
        if self.is_whole():
            return None
        return {"pieces": [[round(p.a, 4), round(p.b, 4), p.on] + ([p.speed, p.back, round(p.hold, 4)]
                                                                    if not p.plain else []) for p in self.pieces],
                "in": round(self.inn, 4), "out": None if self.out is None else round(self.out, 4)}

    def load(self, data) -> bool:
        """The timeline kept in the clip's notes, if it fits the recording."""
        try:
            pieces = []
            for x in data["pieces"]:
                a, b, on = x[:3]
                sp, back, hold = (list(x[3:6]) + [1.0, False, 0.0][len(x[3:6]):]) if len(x) > 3 else (1.0, False, 0.0)
                sp = min(SPEEDS[-1], max(SPEEDS[0], float(sp or 1.0)))
                pieces.append(Piece(max(0.0, float(a)), min(self.duration, float(b)), bool(on), speed=sp,
                                    back=bool(back), hold=min(LONGEST_HOLD, max(0.0, float(hold or 0.0)))))
            pieces = [p for p in pieces if p.length >= self.min - EPS and (p.hold or p.b - p.a >= self.min * 0.5)]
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
        if p.hold:
            first, second = p.copy(hold=off), p.copy(hold=p.hold - off)
        else:
            m = p.src(off)
            first, second = (p.copy(a=m), p.copy(b=m)) if p.back else (p.copy(b=m), p.copy(a=m))
        first.uid = p.uid
        self.pieces[i:i + 1] = [first, second]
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

    def take_out(self, spans) -> float:
        """Takes these stretches of the recording (pauses, say) out of the part saved (between In and Out, pieces
        left out alone): each piece holding one is split around it, the rest moves up. Nothing shorter than a frame
        is left behind. Returns the seconds taken out (0: nothing changed)."""
        spans = sorted((float(a), float(b)) for a, b in spans if float(b) - float(a) > EPS)
        if not spans or not self.pieces:
            return 0.0
        new, removed, s = [], 0.0, 0.0
        lo, hi = self.inn, self.out_t
        for p in self.pieces:
            e = s + p.length
            if not p.on or e <= lo + EPS or s >= hi - EPS or p.hold or p.back:     # (stills and backwards: as they are)
                new.append(p)
                s = e
                continue
            ra, rb = p.src(max(0.0, lo - s)), p.src(min(p.length, hi - s))     # the piece's part inside In…Out
            keep = [[p.a, p.b]]
            for a, b in spans:
                a, b = max(a, ra), min(b, rb)
                if b - a < EPS:
                    continue
                nk = []
                for x, y in keep:
                    if b <= x + EPS or a >= y - EPS:
                        nk.append([x, y])
                        continue
                    if a - x >= self.min * p.speed:
                        nk.append([x, a])
                    if y - b >= self.min * p.speed:
                        nk.append([b, y])
                keep = nk
            removed += p.length - sum(y - x for x, y in keep) / p.speed
            for k, (x, y) in enumerate(keep):
                q = p.copy(a=x, b=y, on=True)
                if k == 0:
                    q.uid = p.uid
                new.append(q)
            s = e
        if removed < EPS or not any(q.on for q in new):
            return 0.0
        self.pieces = new
        if self.out is not None:
            self.out = max(self.inn + self.min, self.out - removed)
        self._clamp()
        return removed

    def trim_start(self, i: int, src: float) -> bool:
        """Piece i starts (as it plays) at this moment of the recording; everything after it moves (a ripple trim)."""
        p = self.pieces[i]
        return self.trim_start_len(i, p.length - p.off(src)) if not p.hold else False

    def trim_end(self, i: int, src: float) -> bool:
        """Piece i ends (as it plays) at this moment of the recording."""
        p = self.pieces[i]
        return self.trim_end_len(i, p.off(src)) if not p.hold else False

    def _room(self, p: Piece, at_end: bool) -> float:
        """How much longer piece p can get at its end (or start) as it plays, seconds of the timeline."""
        if p.hold:
            return LONGEST_HOLD - p.hold
        rec = (self.duration - p.b) if at_end != p.back else p.a      # the recording past the end it plays last/first
        return max(0.0, rec / p.speed)

    def trim_start_len(self, i: int, n: float) -> bool:
        """Piece i made n seconds long (as it plays) by moving its start; everything after it moves (a ripple trim)."""
        p = self.pieces[i]
        n = max(self.min, min(p.length + self._room(p, False), n))
        if abs(n - p.length) < EPS:
            return False
        if p.hold:
            p.hold = n
        elif p.back:
            p.b = min(self.duration, p.a + n * p.speed)
        else:
            p.a = max(0.0, p.b - n * p.speed)
        self._clamp()
        return True

    def trim_end_len(self, i: int, n: float) -> bool:
        """Piece i made n seconds long (as it plays) by moving its end."""
        p = self.pieces[i]
        n = max(self.min, min(p.length + self._room(p, True), n))
        if abs(n - p.length) < EPS:
            return False
        if p.hold:
            p.hold = n
        elif p.back:
            p.a = max(0.0, p.b - n * p.speed)
        else:
            p.b = min(self.duration, p.a + n * p.speed)
        self._clamp()
        return True

    def roll_limits(self, i: int) -> tuple[float, float]:
        """How far the cut after piece i can move (a rolling edit): (earliest, latest), in seconds of the timeline from
        where it is."""
        p, q = self.pieces[i], self.pieces[i + 1]
        lo = -min(p.length - self.min, self._room(q, False))
        hi = min(self._room(p, True), q.length - self.min)
        return min(0.0, lo), max(0.0, hi)

    def roll(self, i: int, d: float) -> bool:
        """The cut after piece i moved by d: piece i ends later, the next starts later (lengths change, the total
        doesn't)."""
        if not 0 <= i < len(self.pieces) - 1:
            return False
        lo, hi = self.roll_limits(i)
        d = max(lo, min(hi, d))
        if abs(d) < EPS:
            return False
        p, q = self.pieces[i], self.pieces[i + 1]
        lp, lq = p.length, q.length
        self.trim_end_len(i, lp + d)
        self.trim_start_len(i + 1, lq - d)
        return True

    def slip(self, i: int, d: float) -> bool:
        """Piece i shows another stretch of the recording, as long, at the same place (d: seconds of the timeline; a
        still shows another moment)."""
        p = self.pieces[i]
        d = d * (1.0 if p.hold else p.speed)
        top = self.duration - (self.min if p.hold else 0.0)
        d = max(-p.a, min(top - p.b if not p.hold else top - p.a, d))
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
        copies = [p.copy() for p in self.pieces if p.uid in uids]
        to = max(0, min(len(self.pieces), to))
        self.pieces[to:to] = copies
        return [p.uid for p in copies]

    def set_speed(self, uids, speed: float) -> bool:
        """The pieces play this fast (0.5: slowed to half); stills stay as they are. The timeline after them moves."""
        speed = min(SPEEDS[-1], max(SPEEDS[0], float(speed)))
        changed = False
        for p in self.pieces:
            if p.uid in set(uids) and not p.hold and abs(p.speed - speed) > 1e-6:
                p.speed = speed
                changed = True
        if changed:
            self._clamp()
        return changed

    def set_back(self, uids, back: bool) -> bool:
        """The pieces played backwards (or forwards again)."""
        changed = False
        for p in self.pieces:
            if p.uid in set(uids) and not p.hold and p.back != back:
                p.back = back
                changed = True
        return changed

    def freeze(self, t: float, hold: float) -> int:
        """A still of the moment shown at t, hold seconds long, put in at t (the piece there cut around it). Returns
        its uid (0: nothing done)."""
        i = self.index_at(t)
        if i < 0 or hold <= 0:
            return 0
        s, e = self.span(i)
        p = self.pieces[i]
        src = p.src(t - s)
        if p.hold:
            at = i + 1
        elif t - s < self.min:
            at = i
        elif e - t < self.min:
            at = i + 1
        else:
            self.cut(t)
            at = i + 1
        a = max(0.0, min(src, self.duration - self.min))
        still = Piece(a, a + self.min, p.on, hold=min(LONGEST_HOLD, max(self.min, hold)))
        self.pieces.insert(at, still)
        self._clamp()
        return still.uid

    def replay(self, uids, speed: float) -> list[int]:
        """The pieces played again straight after the last of them, at this speed (an instant replay); their uids."""
        idx = [i for i, p in enumerate(self.pieces) if p.uid in set(uids)]
        if not idx:
            return []
        copies = [self.pieces[i].copy() for i in idx]
        for c in copies:
            if not c.hold:
                c.speed = min(SPEEDS[-1], max(SPEEDS[0], float(speed)))
        self.pieces[idx[-1] + 1:idx[-1] + 1] = copies
        self._clamp()
        return [c.uid for c in copies]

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
        return tuple((p.a, p.b, p.on, p.uid, p.speed, p.back, p.hold) for p in self.pieces), self.inn, self.out

    def restore(self, st: tuple):
        pieces, self.inn, self.out = st
        self.pieces = [Piece(*x) for x in pieces]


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
