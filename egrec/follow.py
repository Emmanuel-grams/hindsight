"""Where the action is, for an upright crop that follows it across the picture.

The clip is looked at small and grey, ten frames a second; what changed from one frame to the next is added up down
each column, and the action is where most of it is. Its path is smoothed (it glides, it doesn't jump at every
flicker) and kept from moving faster than a picture's width in two seconds; where nothing moves it stays put. In a
game seen from the player's eyes everything moves when the view turns, so it stays near the middle, where the
crosshair is."""
from __future__ import annotations

import subprocess

import numpy as np

from . import paths

RATE = 10                       # frames a second looked at
SIZE = (96, 54)
SMOOTH = 0.8                    # seconds: how slowly it follows
MAX_SPEED = 0.5                 # picture widths a second at most


def centres(path: str, start: float, end: float, cancel=lambda: False) -> list[tuple[float, float]]:
    """[(time in the recording, where the action is across: 0…1)], RATE a second."""
    w, h = SIZE
    cmd = [paths.ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", f"{max(0.0, start):.3f}",
           "-t", f"{max(0.1, end - start):.3f}", "-i", path, "-an", "-vf",
           f"fps={RATE},scale={w}:{h}:flags=area,format=gray", "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=paths.no_window())
    out: list[tuple[float, float]] = []
    prev = None
    c = 0.5
    i = 0
    cols = np.arange(w, dtype=np.float64)
    try:
        while True:
            if cancel():
                p.kill()
                return []
            buf = p.stdout.read(w * h)
            if len(buf) < w * h:
                break
            f = np.frombuffer(buf, np.uint8).reshape(h, w).astype(np.int16)
            if prev is not None:
                e = np.abs(f - prev).sum(axis=0).astype(np.float64)
                e = np.maximum(0.0, e - np.median(e) - 2.0 * h)          # the steady flicker everywhere left out
                total = e.sum()
                if total > 8.0 * h:                                     # enough moved to say where
                    c = float((e * cols).sum() / total + 0.5) / w
            prev = f
            out.append((start + i / RATE, c))
            i += 1
    finally:
        if p.poll() is None:
            p.kill()
    return smooth(out)


def smooth(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Forward and back (so it isn't late), then no faster than MAX_SPEED."""
    if len(pts) < 2:
        return pts
    k = 1.0 / (RATE * SMOOTH)
    v = [p for _, p in pts]
    for rng in (range(1, len(v)), range(len(v) - 2, -1, -1)):
        for i in rng:
            j = i - 1 if rng.step == 1 else i + 1
            v[i] = v[j] + (v[i] - v[j]) * k
    step = MAX_SPEED / RATE
    for i in range(1, len(v)):
        v[i] = min(v[i - 1] + step, max(v[i - 1] - step, v[i]))
    return [(t, x) for (t, _), x in zip(pts, v)]


def crop_path(cs: list[tuple[float, float]], width: int, height: int) -> list[tuple[float, float]]:
    """Centres to where an upright 9:16 crop is (0 at the left edge … 1 at the right), for those times."""
    cw = min(1.0, height * 9 / 16 / max(1, width))
    if cw >= 1.0:
        return [(t, 0.5) for t, _ in cs]
    return [(t, min(1.0, max(0.0, (c - cw / 2) / (1 - cw)))) for t, c in cs]


def in_part(path: list[tuple[float, float]], parts: list[tuple[float, float]], every: float = 0.5,
            tolerance: float = 0.01) -> list[tuple[float, float]]:
    """A path in the recording's time, for the saved part: in its time (the kept parts one after another), a point
    every `every` seconds at most, and points that a straight line between their neighbours gives anyway left out."""
    if not path:
        return []
    out: list[tuple[float, float]] = []
    at = 0.0
    for a, b in parts:
        n = max(1, int((b - a) / every))
        for i in range(n + 1):
            t = a + (b - a) * i / n
            out.append((at + t - a, where_at(path, t)))
        at += b - a
    keep = [out[0]]
    for i in range(1, len(out) - 1):
        (t0, p0), (t1, p1), (t2, p2) = keep[-1], out[i], out[i + 1]
        guess = p0 + (p2 - p0) * (t1 - t0) / max(1e-6, t2 - t0)
        if abs(guess - p1) > tolerance:
            keep.append(out[i])
    keep.append(out[-1])
    return keep


def where_at(path: list[tuple[float, float]], t: float) -> float:
    if t <= path[0][0]:
        return path[0][1]
    lo, hi = 0, len(path) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if path[mid][0] <= t:
            lo = mid
        else:
            hi = mid
    (t0, p0), (t1, p1) = path[lo], path[hi]
    if t >= t1:
        return p1
    return p0 + (p1 - p0) * (t - t0) / max(1e-6, t1 - t0)
