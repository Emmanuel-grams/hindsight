"""Clips that save themselves when it gets loud: a shout into the microphone, an explosion or a crowd in the game.

What counts as loud is measured against what has been usual lately for that sound (the last minute of it while
there was sound at all), so a quiet player and a loud game both work without setting a level: a moment has to be
clearly louder than three quarters of what came before, for a moment and not a click, and the sound has to be there
at all (silence, then talking, isn't loud). After a clip, the next can't come before that one ends."""
from __future__ import annotations

from collections import deque

SENSITIVITY = {"low": 15.0, "medium": 11.0, "high": 8.0}      # dB louder than usual
ACTIVE = -55.0          # sound at all (LUFS, or dB for a mix of programs): quieter is silence and isn't learned from
FLOOR = -40.0           # never loud below this, however quiet it was
HOLD = 0.3              # loud for this long, so a click or a pop doesn't count (s)
LEARN = 5.0             # this much sound heard before anything counts (s)
HISTORY = 600           # the last minute of levels with sound, ten a second


class Detector:
    """One sound's levels in, a moment out (feed() says True once for each loud moment)."""

    def __init__(self, margin: float = SENSITIVITY["medium"], cooldown: float = 30.0, step: float = 0.1):
        self.margin, self.cooldown, self.step = float(margin), float(cooldown), float(step)
        self.levels: deque[float] = deque(maxlen=HISTORY)
        self.since: float | None = None
        self.quiet_until = 0.0
        self._usual = None

    def usual(self) -> float | None:
        """Three quarters of the recent levels with sound are at or below this; None while still learning."""
        if len(self.levels) < LEARN / self.step:
            return None
        if self._usual is None:
            v = sorted(self.levels)
            self._usual = v[int(len(v) * 0.75)]
        return self._usual

    def threshold(self) -> float | None:
        u = self.usual()
        return None if u is None else max(u + self.margin, FLOOR)

    def feed(self, level: float | None, t: float) -> bool:
        if level is None or level != level:                 # no reading (or NaN): nothing to say
            self.since = None
            return False
        th = self.threshold()
        loud = th is not None and level >= th
        if loud:
            if self.since is None:
                self.since = t
            if t - self.since >= HOLD - 1e-6 and t >= self.quiet_until:
                self.since = None
                self.quiet_until = t + self.cooldown
                return True
            return False
        self.since = None
        if level > ACTIVE:                                  # learned from: sound, but not the loud moments
            self.levels.append(level)
            self._usual = None
        return False

    def reset(self):
        self.levels.clear()
        self.since = None
        self._usual = None
