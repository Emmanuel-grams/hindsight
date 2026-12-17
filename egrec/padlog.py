"""The controller's command history, as data: every change of a controller's directions and buttons with its time on
the same clock as the picture (time.perf_counter()), read by egcore (bin\\egcore.dll) about a thousand times a second
while Settings › Keys › Controller › Command history is on.

Kept for as long as the replay (and from the start of a recording), then placed beside each clip and recording saved
from it as `<video>.inputs`: a few KB a minute, never drawn into the recording, so it can be shown, restyled or left
out afterwards. Cuts, speed, joins and Save over carry it along as they carry markers (cut()). Drawing it is padview's.

A `.inputs` file: {"v": 1, "devices": {"0": {"kind": "xinput", "name": ""}}, "events": [[ms, device, dirs, buttons]]},
ms from the start of the file, each event a new state of that device (the state at the start is the first event)."""
from __future__ import annotations

import ctypes
import json
import os
import threading
import time
from array import array
from bisect import bisect_left, bisect_right

from PySide6.QtCore import QObject, QTimer, Signal

from . import egcore
from .sequence import as_part

UP, DOWN, LEFT, RIGHT = 1, 2, 4, 8
XBOX = ["A", "B", "X", "Y", "LB", "RB", "LT", "RT", "View", "Menu", "LS", "RS"]     # XInput's buttons, by bit
SUFFIX = ".inputs"
MARGIN = 30.0               # seconds kept beyond the replay's length
FPS = 60                    # fighting games count in sixtieths of a second
MAX_COUNT = 99              # a line's frame count stops there, as the games' do


def _code(dev: int, dirs: int, buttons: int) -> int:
    return (buttons & 0xFFFFFFFF) | (dirs & 0xFF) << 32 | (dev & 0xFF) << 40


def _split(code: int) -> tuple[int, int, int]:
    return code >> 40 & 0xFF, code >> 32 & 0xFF, code & 0xFFFFFFFF


class Log(QObject):
    """Reads the controllers while the history is on; what's been pressed for the last few minutes, compactly (16
    bytes a change)."""
    live = Signal()                 # new changes, while a live view watches

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        self._t = array("d")
        self._c = array("Q")
        self._lock = threading.Lock()
        self._now: dict[int, tuple[int, int]] = {}         # device -> (dirs, buttons) last read
        self.devices: dict[int, dict] = {}
        self._buf = (egcore.PadEvent * 1024)()
        self._pruned = 0.0
        self.keep_from = None       # callable: a time to keep everything since (a recording's start), or None
        self.watchers = 0           # live views: changes passed on at once
        self._borrowed = 0          # Settings' button pictures: read while it's open, history on or not
        self._timer = QTimer(self, interval=250, timeout=self.drain)
        settings.changed.connect(lambda k: k == "inputs_on" and self.update())
        self.update()

    @staticmethod
    def available() -> bool:
        return egcore.lib() is not None

    @property
    def running(self) -> bool:
        d = egcore.lib()
        return d is not None and bool(d.egp_running())

    def update(self):
        d = egcore.lib()
        want = d is not None and (bool(self.s["inputs_on"]) or self._borrowed > 0)
        if want and not self._timer.isActive():
            d.egp_start()
            self._timer.start()
        elif not want and self._timer.isActive():
            self._timer.stop()
            d.egp_stop()
            with self._lock:                        # turned off: nothing of it kept
                del self._t[:]
                del self._c[:]
                self._now.clear()

    def borrow(self, on: bool):
        """Reading wanted for a while whether the history is on or not (to find which button is which)."""
        self._borrowed = max(0, self._borrowed + (1 if on else -1))
        self.update()

    def watch(self, on: bool):
        """A live view opens (or closes): changes are fetched each frame while one is open."""
        self.watchers = max(0, self.watchers + (1 if on else -1))
        self._timer.setInterval(16 if self.watchers else 250)

    def shutdown(self):
        self._timer.stop()
        d = egcore.lib()
        if d is not None:
            d.egp_stop()

    def drain(self):
        d = egcore.lib()
        if d is None:
            return
        got = False
        with self._lock:
            while True:
                n = d.egp_read(self._buf, len(self._buf))
                for e in self._buf[:n]:
                    self._t.append(e.t)
                    self._c.append(_code(e.dev, e.dirs, e.buttons))
                    self._now[e.dev] = (e.dirs, e.buttons)
                    if e.dev not in self.devices:
                        self._devices_read(d)
                got = got or n > 0
                if n < len(self._buf):
                    break
            now = time.perf_counter()
            if now - self._pruned > 5:
                self._prune(now)
                self._pruned = now
        if got and self.watchers:
            self.live.emit()

    def _devices_read(self, d):
        n = d.egp_devices(None, 0)
        if n <= 0:
            return
        out = ctypes.create_string_buffer(n)
        d.egp_devices(out, n)
        try:
            for x in json.loads(out.raw[:n].decode("utf-8", "replace")):
                self.devices[int(x["id"])] = {"kind": str(x.get("kind", "")), "name": str(x.get("name", "")),
                                              "buttons": int(x.get("buttons", 0))}
        except (ValueError, KeyError, TypeError):
            pass

    def _prune(self, now: float):
        """Forgets what's older than the replay needs (or a recording), keeping each device's state at the cut."""
        cut = now - float(self.s["replay_seconds"] or 120) - MARGIN
        if self.keep_from is not None:
            k = self.keep_from()
            if k is not None:
                cut = min(cut, k)
        i = bisect_left(self._t, cut)
        if i <= 0:
            return
        state: dict[int, int] = {}
        for c in self._c[:i]:
            dev, dirs, buttons = _split(c)
            state[dev] = c
        del self._t[:i]
        del self._c[:i]
        keep = [c for c in state.values() if _split(c)[1:] != (0, 0)]
        if keep:
            self._t[0:0] = array("d", [cut] * len(keep))
            self._c[0:0] = array("Q", keep)

    def state(self, dev: int) -> tuple[int, int]:
        return self._now.get(dev, (0, 0))

    def recent(self, since: float) -> list[tuple[float, int, int, int]]:
        """(t, device, dirs, buttons) since then, with each device's state at that moment first."""
        with self._lock:
            return _span(self._t, self._c, since, float("inf"))

    def place(self, segs) -> dict | None:
        """The changes in a file joined from these pieces (Segment: t0, start, end), in its time; None if no
        controller was used in it (or the history is off: read for Settings only)."""
        if not self.s["inputs_on"]:
            return None
        self.drain()
        out: list[list] = []
        at = 0.0
        with self._lock:
            for g in segs:
                lo, hi = g.t0 + g.start, g.t0 + g.end
                for t, dev, dirs, buttons in _span(self._t, self._c, lo, hi):
                    out.append([int(round((at + t - lo) * 1000)), dev, dirs, buttons])
                at += g.end - g.start
        out = _tidy(out)
        if not any(e[2] or e[3] for e in out):
            return None
        used = sorted({e[1] for e in out})
        return {"v": 1, "devices": {str(k): self.devices.get(k, {"kind": "xinput" if k < 16 else "hid", "name": ""})
                                    for k in used}, "events": out}


def _span(ts, cs, lo: float, hi: float) -> list[tuple[float, int, int, int]]:
    """Changes in lo…hi, each device's state at lo first (nothing held too: a piece after a gap lets go of what the
    one before held; _tidy drops what says nothing new)."""
    i, j = bisect_right(ts, lo), bisect_left(ts, hi)
    state: dict[int, int] = {}
    for c in cs[:i]:
        state[_split(c)[0]] = c
    out = []
    for c in state.values():
        dev, dirs, buttons = _split(c)
        out.append((lo, dev, dirs, buttons))
    for k in range(i, j):
        dev, dirs, buttons = _split(cs[k])
        out.append((ts[k], dev, dirs, buttons))
    return out


def _tidy(events: list[list]) -> list[list]:
    """In time order; a state the same as its device's last one dropped."""
    events.sort(key=lambda e: e[0])
    last: dict[int, tuple] = {}
    out = []
    for e in events:
        st = (e[2], e[3])
        if last.get(e[1], (0, 0)) == st:
            continue
        last[e[1]] = st
        out.append(e)
    return out


# ---------------------------------------------------------------- the file beside a video

def read(path: str) -> dict | None:
    try:
        with open(path + SUFFIX, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        return None
    ev = []
    for e in data["events"]:
        if isinstance(e, list) and len(e) == 4 and all(isinstance(x, (int, float)) for x in e):
            ev.append([int(e[0]), int(e[1]), int(e[2]) & 0xFF, int(e[3]) & 0xFFFFFFFF])
    data["events"] = ev
    if not isinstance(data.get("devices"), dict):
        data["devices"] = {}
    return data if ev else None


def write(path: str, data: dict | None) -> bool:
    """Puts the changes beside the video (hidden, as its other notes); None takes them away."""
    side = path + SUFFIX
    if not data or not data.get("events"):
        try:
            os.remove(side)
        except OSError:
            pass
        return True
    tmp = side + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
        if os.path.exists(side):
            ctypes.windll.kernel32.SetFileAttributesW(side, 0x80)     # a hidden file can't be replaced
        os.replace(tmp, side)
        ctypes.windll.kernel32.SetFileAttributesW(side, 0x2)
        return True
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def cut(data: dict | None, parts: list[tuple[float, float]], speed: float = 1.0) -> dict | None:
    """The changes as they are in a file saved from these parts (seconds of the clip, joined in this order) at this
    speed: those in parts left out go, each part starts with what was held then."""
    if not data:
        return None
    ev = data["events"]
    ts = [e[0] / 1000 for e in ev]
    devs = sorted({e[1] for e in ev})
    out: list[list] = []
    at = 0.0
    sp = max(0.05, float(speed or 1.0))
    for x in parts:
        p = as_part(x)
        a, b = p
        i, j = bisect_right(ts, a), bisect_left(ts, b)
        held: dict[int, list] = {}
        for e in ev[:i]:
            held[e[1]] = e
        for dev in devs:                            # what's held as the part starts (let go too: _tidy sorts it out)
            e = held.get(dev, (0, dev, 0, 0))
            out.append([int(round(at * 1000)), dev, e[2], e[3]])
        if not p.back and not p.hold:               # (backwards or a still: what was held, as it was)
            for e in ev[i:j]:
                out.append([int(round((at + (e[0] / 1000 - a) / p.speed / sp) * 1000)), e[1], e[2], e[3]])
        at += p.out_len / sp
    out = _tidy(out)
    if not any(e[2] or e[3] for e in out):
        return None
    used = {e[1] for e in out}
    return {"v": 1, "devices": {k: v for k, v in data.get("devices", {}).items() if int(k) in used} or
            {str(k): {} for k in used}, "events": out, **({"speed": round(sp * float(data.get("speed", 1.0)), 4)}
                                                           if sp != 1 or data.get("speed") else {})}


def join(datas: list[tuple[dict | None, float]]) -> dict | None:
    """Several files' changes, one after another: (data, where that file starts in the joined one, seconds)."""
    out: list[list] = []
    devices: dict = {}
    for data, at in datas:
        if not data:
            continue
        devices.update(data.get("devices", {}))
        out.extend([int(round(at * 1000 + e[0])), e[1], e[2], e[3]] for e in data["events"])
    out = _tidy(out)
    return {"v": 1, "devices": devices, "events": out} if any(e[2] or e[3] for e in out) else None


def main_device(data: dict | None) -> int:
    """The controller used most in it."""
    if not data:
        return -1
    n: dict[int, int] = {}
    for e in data["events"]:
        n[e[1]] = n.get(e[1], 0) + 1
    return max(n, key=n.get) if n else -1


def device_events(data: dict | None, dev: int) -> list[tuple[float, int, int]]:
    """(seconds, dirs, buttons) of one controller."""
    if not data:
        return []
    return [(e[0] / 1000, e[2], e[3]) for e in data["events"] if e[1] == dev]


def rows(events: list[tuple[float, int, int]], times: list[float], t: float, lines: int,
         speed: float = 1.0) -> list[tuple[int, int, int]]:
    """The lines shown at t (seconds of events' time), newest first: (dirs, buttons, frames). The newest one's frames
    count up as it's held; each frame is a sixtieth of a second of the game (slowed down, still the game's frames)."""
    i = bisect_right(times, t + 1e-9)
    out = []
    end = t
    k = i - 1
    while k >= 0 and len(out) < lines:
        at, dirs, buttons = events[k]
        game = (end - at) * max(0.05, speed)
        frames = int(game * FPS + 1e-6) + 1 if not out else max(1, int(round(game * FPS)))
        out.append((dirs, buttons, min(MAX_COUNT, frames)))
        end = at
        k -= 1
    return out
