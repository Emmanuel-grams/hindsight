"""Hide chosen windows (Settings › Capture › Hide windows): the programs chosen there are covered in recordings, instant
replay and screenshots, wherever their windows are on what is recorded, following them as they move, and only where
they can be seen.

FFmpeg draws the covers (pairs of filled boxes for each screen's picture, moved while it runs through its zmq filter
on 127.0.0.1); egcore (covers.rs) follows the windows and moves them. Screenshots are covered here, as they're taken.
Covering needs the picture on the processor, as the camera does. Measured at 1080p 60 fps: on the graphics card 3 % of
a core; on the processor 36 %; with the covers, none showing, the same; two large ones showing (1.3 million
pixels), 56 %."""
from __future__ import annotations

import ctypes
import socket

from . import egcore

SLOTS = 8                       # covers for each screen's picture; more windows in pieces are joined to fit
COLOUR = "0x202024"             # the covers: a dark grey


def available() -> bool:
    return egcore.lib() is not None


def programs(settings) -> list[str]:
    """The chosen programs' file names (discord.exe), when hiding is on."""
    if not settings["cover_on"]:
        return []
    out = []
    for p in settings["cover_programs"] or []:
        if isinstance(p, str) and p.strip() and p.strip().lower() not in out:
            out.append(p.strip().lower())
    return out


def _names(progs: list[str]) -> str:
    return "\n".join(progs)


def visible(progs: list[str]) -> list[tuple[int, int, int, int]]:
    """The visible parts of the chosen programs' windows now: (left, top, right, bottom) in desktop pixels."""
    d = egcore.lib()
    if d is None or not progs:
        return []
    cap = 256
    buf = (ctypes.c_int32 * (cap * 4))()
    n = d.egv_visible(_names(progs), buf, cap)
    if n < 0:
        return []
    return [tuple(buf[i * 4:i * 4 + 4]) for i in range(min(n, cap))]


def free_port() -> int:
    """A port on 127.0.0.1 nothing is using now, for FFmpeg's zmq filter."""
    with socket.socket() as s:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Area:
    """One graph's picture: desk = (left, top, right, bottom) of the desktop it shows; frame = (x, y, w, h) where that
    lands in frames of size (W, H)."""

    def __init__(self, desk: tuple, frame: tuple, size: tuple, slots: int = SLOTS):
        self.desk, self.frame, self.size, self.slots = desk, frame, size, slots
        self.port = free_port()
        self.initial: list[tuple[int, int, int, int] | None] = [None] * slots

    def c(self) -> egcore.CoverArea:
        l, t, r, b = self.desk
        x, y, w, h = self.frame
        return egcore.CoverArea(self.port, self.slots, int(l), int(t), int(r), int(b), float(x), float(y), float(w),
                                float(h), int(self.size[0]), int(self.size[1]))

    def chain(self) -> str:
        """The filters to put in this graph, after its picture is on the processor at its size (BGRA): the zmq filter
        and the boxes, those covering a window now already on."""
        f = [f"zmq=b='tcp\\://127.0.0.1\\:{self.port}'"]
        for i, r in enumerate(self.initial):
            for k in "ab":
                on = r is not None and k == "a"
                x, y, w, h = r if on else (0, 0, 2, 2)
                f.append(f"drawbox@hide{i}{k}=x={x}:y={y}:w={max(1, w)}:h={max(1, h)}:t=fill:c={COLOUR}:replace=1"
                         f":enable={1 if on else 0}")
        return ",".join(f)


def _array(areas: list[Area]):
    arr = (egcore.CoverArea * len(areas))()
    for i, a in enumerate(areas):
        arr[i] = a.c()
    return arr


def plan(progs: list[str], areas: list[Area]) -> bool:
    """Each area's covers as they'd be now (so the first frame is covered already). False without egcore."""
    d = egcore.lib()
    if d is None or not areas:
        return False
    total = sum(a.slots for a in areas)
    out = (ctypes.c_int32 * (total * 4))()
    if d.egv_plan(_names(progs), _array(areas), len(areas), out) != 0:
        return False
    k = 0
    for a in areas:
        a.initial = []
        for _ in range(a.slots):
            x, y, w, h = out[k:k + 4]
            k += 4
            a.initial.append((x, y, w, h) if w > 0 and h > 0 else None)
    return True


def start(progs: list[str], areas: list[Area]) -> bool:
    """Follow the windows for these graphs (FFmpeg running them, or starting to)."""
    d = egcore.lib()
    if d is None or not areas or not progs:
        return False
    total = sum(a.slots for a in areas)
    init = (ctypes.c_int32 * (total * 4))()
    k = 0
    for a in areas:
        for r in a.initial:
            init[k:k + 4] = list(r) if r else [0, 0, 0, 0]
            k += 4
    return d.egv_start(_names(progs), _array(areas), len(areas), init) == 0


def set_programs(progs: list[str]):
    """While it runs: the programs covered from now on (none: every cover off)."""
    d = egcore.lib()
    if d is not None:
        d.egv_names(_names(progs))


def stop():
    d = egcore.lib()
    if d is not None:
        d.egv_stop()


def stats() -> dict:
    d = egcore.lib()
    if d is None:
        return {}
    v = (ctypes.c_double * 6)()
    d.egv_stats(v)
    return dict(zip(("computes", "commands", "refused", "connected", "last_us", "events"), (int(x) for x in v)))


def cover_image(img, progs: list[str], origin: tuple[int, int], scale: float = 1.0):
    """A screenshot (QImage) of the desktop from origin (its top left, desktop pixels; scale: image pixels per desktop
    pixel) with the chosen windows covered, as recordings have them."""
    from PySide6.QtGui import QColor, QPainter
    parts = visible(progs)
    if not parts:
        return img
    p = QPainter(img)
    col = QColor("#" + COLOUR[2:])
    ox, oy = origin
    for l, t, r, b in parts:
        x0 = int((l - ox) * scale) - 2
        y0 = int((t - oy) * scale) - 2
        x1 = int((r - ox) * scale + 0.999) + 2
        y1 = int((b - oy) * scale + 0.999) + 2
        p.fillRect(x0, y0, x1 - x0, y1 - y0, col)
    p.end()
    return img
